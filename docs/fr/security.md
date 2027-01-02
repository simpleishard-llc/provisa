# Modèle de sécurité {: #security-model }

Chaque requête passe par la même gouvernance, quel que soit le langage dans lequel elle est écrite (GraphQL, SQL, Cypher) et la voie par laquelle elle arrive (REST, gRPC, Arrow Flight, JDBC, WebSocket). Il n'existe aucun chemin qui la contourne.

Les contrôles s'appliquent dans l'ordre. Une requête doit passer chacun avant que le suivant ne soit examiné.

[Modèle d'accès](access-model.md) décrit comment la portée, les capacités, les contraintes de lecture et les restrictions d'écriture se combinent en droits d'un rôle.

## Sept dimensions {: #seven-dimensions }

Sept dimensions gouvernent l'accès aux données et aux fonctions de traitement.

| Dimension | Question à laquelle elle répond | Où elle est définie |
|-----------|---------------------|-----------------|
| Capacités | Quelles fonctions un rôle peut-il utiliser ? | [Modèle de droits](#rights-model) |
| Domaines | Quelles tables et entrées de catalogue un rôle atteint-il ? | [Couche 2 : Accès par domaine](#layer-2-domain-access) |
| Restrictions de colonne et restrictions d'écriture | Quelles colonnes un rôle peut-il lire ou écrire ? | [Modèle de permissions des colonnes](#column-permission-model) |
| Portées de colonne | Jusqu'où une colonne s'étend-elle au-delà des rôles nommés ? | [Modèle de permissions des colonnes](#column-permission-model) |
| Masques | Quelle valeur une colonne qu'un rôle lit lui montre-t-elle ? | [Masquage au niveau des colonnes](#column-level-masking) |
| Règles de lignes | Quelles lignes d'une table atteignable un rôle voit-il ? | [Sécurité au niveau des lignes (RLS)](#row-level-security-rls) |
| Régions | Où les données peuvent-elles être stockées et traitées ? | [Résidence des données](#data-residency) |

Qui détient ces droits dépend de la manière dont les rôles sont détenus : attribués directement, dérivés des attributs de l'utilisateur ou assemblés au moment de la requête comme méta-rôle. Voir [Rôles : accordés, dérivés et méta](#roles-granted-derived-and-meta).

Les faux sont une protection d'un environnement (un environnement de test sert les colonnes sensibles falsifiées à chaque rôle), pas une dimension d'accès.

### L'identité est la frontière {: #identity-is-the-boundary }

Provisa n'autorise jamais une personne. Votre fournisseur d'identité prouve qui est quelqu'un. Ensuite, une requête ne porte que ses rôles et ses valeurs d'attribut, ainsi que la région par laquelle elle est arrivée. Chaque restriction de colonne, restriction d'écriture, masque, règle de lignes et décision de résidence est écrit contre ces seuls éléments, si bien qu'une règle continue de fonctionner quand les gens changent de poste.

C'est aussi pourquoi aucune contrainte de lecture ne nomme un individu. Une règle par personne doit être revue chaque fois que le poste de cette personne change, et le nombre de règles croît avec les effectifs plutôt qu'avec le nombre de postes. Des droits écrits contre des rôles et des attributs croissent avec la structure de l'organisation. Ce que vous accordez à une personne, c'est un rôle, ou un droit qui sélectionne à l'intérieur du plafond du rôle. Voir [Contraintes de lecture et autorisations](access-model.md#read-constraints-and-grants).

Les rôles viennent des revendications du fournisseur d'identité. Quand le fournisseur ne les porte pas, ils viennent du propre magasin d'attributions de Provisa (`assignments_source`, voir [Authentification](#authentication)). Les valeurs d'attribut viennent du fournisseur, et le propre enregistrement d'un membre par l'organisation peut en remplacer une.

Pour les petites équipes et le développement, Provisa inclut un fournisseur d'identité minimal. Le fournisseur `basic` tient des comptes locaux, que vous gérez sous Admin › Sécurité › Utilisateurs locaux. Il tient lieu de fournisseur d'identité et ne change rien à l'autorisation : une équipe peut donc commencer avec des comptes locaux et passer plus tard au fournisseur de son organisation sans changer une règle.

### Hiérarchies et héritage {: #hierarchies-and-inheritance }

Les capacités et les domaines forment tous deux des hiérarchies, avec leurs propres règles.

Un rôle détient l'union de ses propres capacités, restrictions de colonne, restrictions d'écriture et résidence, et de ceux de chaque ancêtre. Les règles de lignes se composent autrement. La règle propre d'un rôle prévaut, et quand il n'en a pas, les règles de ses ancêtres sont combinées par OR. Ajouter un parent ne lève jamais une règle de lignes. Les limites de débit et propriétés similaires viennent du rôle lui-même ou du premier ancêtre qui en définit une, cherché en profondeur d'abord. L'accès aux domaines ne descend pas les rôles ; chaque rôle nomme sa propre portée. Rien dans le modèle ne soustrait. Voir [Héritage des rôles](#role-inheritance).

Accorder à un rôle un domaine parent étend sa portée à chaque domaine situé dessous, à toute profondeur, y compris les domaines ajoutés plus tard. La portée descend et ne remonte jamais. Le filtre de lignes d'un domaine parent est combiné par AND dans les tables de chaque domaine enfant. Les colonnes `own-domain` font exception : seuls les rôles auxquels le domaine enfant est directement accordé les reçoivent, même quand la restriction de colonne nomme un rôle qui atteint ce domaine par un parent. Voir [Hiérarchie des domaines](access-model.md#domain-hierarchy).


## Modèle en couches {: #layered-model }

### Couche 0 : Filtrage de l'introspection {: #layer-0-introspection-filtering }

Un rôle ne voit que les tables que son `domain_access` atteint et les colonnes que ses règles `visible_to` autorisent. Le reste n'existe pas pour ce rôle. Impossible de l'interroger, de le compléter automatiquement ou de le deviner. Le schéma GraphQL, le catalogue SQL et le navigateur de schéma de l'éditeur de requêtes montrent tous la même vue restreinte.

Voir [Visibilité du schéma](#schema-visibility).

### Couche 1 : Accès public {: #layer-1-public-access }

Une colonne publiée avec la portée `public` est servie à chaque rôle de l'organisation, même à un rôle dont le `domain_access` n'atteint pas le domaine de la table. Ce rôle voit la table avec ses colonnes publiques et rien d'autre. Une colonne de portée `listed` montre le nom de sa table et son propre nom dans le catalogue de chaque rôle, et ne sert rien. Rien n'est listé ni public tant que la personne qui a enregistré la table ne l'a pas décidé. Voir [Colonnes publiques](#public-columns).

### Couche 2 : Accès par domaine {: #layer-2-domain-access }

Chaque rôle a une liste `domain_access` d'identifiants de domaine, et une requête qui touche une table d'un autre domaine est refusée avant de s'exécuter. C'est la frontière grossière de propriété. Un rôle RH n'atteint pas les tables financières, quelle que soit la façon dont le SQL est écrit.

Voir [Modèle de droits](#rights-model).

### Couche 3 : Sécurité au niveau des lignes {: #layer-3-row-level-security }

Une fois l'accès par domaine établi, le filtre de lignes du rôle pour chaque table est ajouté à chaque `SELECT` sous forme de prédicat `WHERE`, évalué sur les données brutes. Un responsable régional qui lance `SELECT *` sur la table partagée des commandes ne récupère toujours que les lignes de sa région.

Voir [Sécurité au niveau des lignes (RLS)](#row-level-security-rls).

### Couche 4 : Visibilité et masquage des colonnes {: #layer-4-column-visibility-and-masking }

Une colonne dont la liste `visible_to` exclut votre rôle disparaît du résultat. Une colonne masquée voit ses valeurs remplacées avant qu'elles ne quittent le serveur, par une expression régulière, une constante ou une troncature. Cela vaut dans chaque langage de requête et chaque format de sortie.

Voir [Modèle de permissions des colonnes](#column-permission-model) et [Masquage des colonnes](#column-level-masking).

### Couche 5 : Garde des prédicats {: #layer-5-predicate-guard }

Vous ne pouvez pas filtrer sur une colonne masquée. `WHERE` et `HAVING` la refusent dès l'analyse de la requête. Sinon, un appelant pourrait retrouver la vraie valeur par recherche dichotomique, filtre après filtre, alors que chaque résultat qu'il a vu était masqué.

### Gouvernance des relations (V002) {: #relationship-governance-v002 }

Une jointure SQL doit suivre une relation enregistrée et approuvée, et toute autre jointure est refusée. Chaque relation porte une raison et une description qui expliquent aux personnes et à l'IA pourquoi ce chemin existe. Voyez-la comme une politique de gouvernance plutôt que comme une frontière de sécurité. Les couches 2 à 5 tiennent quelles que soient les jointures, si bien que contourner la garde n'expose rien que le rôle ne puisse lire avec deux requêtes séparées. Les tentatives de contournement sont journalisées.

Il y a deux façons de passer V002. La première est une capacité : un rôle qui détient `ignore_relationships` peut joindre des relations que le catalogue ne couvre pas. Parmi les rôles fournis, seul `modeler` la détient, parce que son travail consiste à établir le modèle ; `analyst` ne l'a pas.

La seconde exige deux choses à la fois :

1. **Drapeau du rôle** : `relationship_guard: false` dans la définition du rôle (la valeur par défaut est `true`).
2. **Désactivation par requête** : le commentaire `--relationship-guard=false` dans le SQL, ou `// relationship-guard=false` dans le Cypher.

L'une sans l'autre ne fait rien.

**Le mode haute sécurité verrouille la garde.** Avec `security.mode: high`, aucune des deux voies ne fonctionne. `ignore_relationships` et `relationship_guard: false` sont tous deux ignorés, et chaque jointure doit figurer dans le catalogue approuvé. La redondance est voulue, si bien qu'un rôle de production qui a reçu la capacité par erreur ne peut toujours pas sortir du modèle.

**GraphQL** ignore V002. Ses relations viennent du modèle, elles sont donc déjà approuvées.

**SQL et Cypher** appliquent V002 par défaut, avec la désactivation à deux conditions décrite plus haut.

**pgwire** applique le même contrôle que SQL. Le commentaire `--relationship-guard=false` est retiré avant que la requête n'atteigne la base de données.

---

Les couches s'additionnent. Un rôle avec un accès par domaine, des filtres de lignes et des colonnes masquées a tout cela en vigueur en même temps. Ajouter une source, une colonne ou une relation n'oblige pas à toucher chaque règle, car chaque couche se configure à part et s'applique à toute requête qui atteint ce qu'elle gouverne.

---

## Modèle de droits {: #rights-model }

Un rôle détient des capacités, et une capacité ouvre une fonction : interroger, enregistrer des sources, modifier le glossaire, gérer les contrôles de qualité des données. Ce que la fonction lit ou modifie ensuite est limité par les contraintes de lecture et les restrictions d'écriture du rôle. Aucune capacité ne va au-delà, et aucun rôle n'est superutilisateur. Contourner la gouvernance des relations est aussi une capacité, détenue par le rôle standard Modeler, et le mode haute sécurité l'ignore.

Provisa fournit des rôles standard, de Viewer à Org admin, et vous construisez vos propres rôles comme enfants de ceux-ci. Chaque rôle standard remplit une seule fonction. Developer rédige le modèle et n'écrit aucune donnée ; Data writer écrit des données ; Member admin gère les membres et leurs rôles. [Modèle d'accès](access-model.md#capabilities) liste chaque rôle standard et ce qu'il ajoute.

Vous pouvez détenir plusieurs rôles, et par défaut vous agissez avec leur union. Ce que vous pouvez faire dans un environnement ne vient que des rôles qui vous y sont attribués : la production est donc restreinte en y attribuant des rôles plus étroits. [Environnements](environments.md#authorization) montre comment.

### Héritage des rôles {: #role-inheritance }

Les droits et les listes de rôles s'héritent différemment.

| | Le rôle enfant reçoit |
|---|---|
| **Droits** (capacités, domaines, régions) | Ce qui est donné à l'enfant, restreint à ce que détiennent ses rôles parents |
| **Listes de rôles** (restrictions de colonne, et les rôles qu'une métrique, une fonction ou un webhook nomme) | Chaque liste qui nomme un rôle parent admet aussi l'enfant, à côté des listes qui nomment l'enfant |

Un rôle nomme ses parents sur la page Sécurité sous « Hérite de ». Un rôle parent qui détient `query` et `export` ne peut donner à un rôle enfant que `query`. Cet enfant détient `query`. Enregistrer `export` sur le rôle enfant est refusé, en nommant ce droit, car aucun parent ne détient `export`. Un rôle sans parents détient exactement ce que vous lui donnez.

Vous ne pouvez donner à un rôle enfant l'accès à un domaine que si vous détenez vous-même ce domaine.

Les filtres de lignes suivent la même logique. Le prédicat de lignes d'un rôle enfant est la règle propre de l'enfant AND l'OR des règles de chaque parent. Un rôle parent sans règle de lignes admet toutes les lignes : un seul parent permissif lève donc cette restriction pour le rôle enfant.

Les propriétés (limite de débit, limite de lignes, variables de session) viennent d'abord du rôle lui-même. Quand un rôle n'en définit aucune, le premier ancêtre qui en déclare une la fournit. Les parents sont cherchés en profondeur d'abord, dans l'ordre où ils sont déclarés.

Rien dans le modèle ne soustrait. Un rôle qui doit manquer d'une capacité héritée a besoin de parents plus étroits. [Modèle d'accès](access-model.md#no-deny) couvre chacun des autres usages d'un refus.

## Rôles : accordés, dérivés et méta {: #roles-granted-derived-and-meta }

Trois sortes de rôles fonctionnent ensemble dans le modèle d'accès de Provisa. La page Rôles liste les deux premières ensemble ; un méta-rôle n'est jamais listé.

### Rôles accordés {: #granted-roles }

Un rôle accordé est attribué directement à un utilisateur. Il détient des capacités, un accès aux domaines et des filtres de lignes. Quand un rôle enfant a des rôles parents, l'enfant détient ce qui lui est donné, restreint à ce que détiennent les rôles parents. Un rôle parent qui détient un droit ne le transmet pas automatiquement à un rôle enfant. Le droit doit être donné explicitement à l'enfant, et l'enfant ne peut recevoir que des droits qu'au moins un parent détient. Les listes de rôles fonctionnent autrement. Une restriction de colonne, une métrique, une fonction ou un webhook qui nomme un rôle parent admet aussi chaque rôle enfant. Aucune action explicite n'est nécessaire. Un rôle sans capacités ne peut rien faire des données. Il peut porter un nom ou des valeurs de session, être nommé par une commande, ou servir de parent que seules des listes de rôles nomment.

Pour la façon dont les entrées de masque se résolvent le long de la chaîne de rôles, voir [Masquage au niveau des colonnes](#column-level-masking).

### Attributions qui expirent et inutilisées {: #expiring-and-unused-grants }

Une attribution que Provisa détient peut prendre fin. Une attribution accordée avec une expiration n'est plus détenue à partir de cet instant, pour chaque requête. Un rôle peut indiquer `inactivity_days` : une attribution de ce rôle dont aucune requête n'a dépendu pendant plus longtemps, compté à partir du plus récent de son dernier usage et de sa création, est supprimée. Les rôles issus des revendications ou des correspondances de rôles d'un fournisseur d'identité sont limités dans le temps par le fournisseur ; fixez-y leur expiration. Les rôles dérivés et les méta-rôles n'expirent jamais.

Une requête a dépendu d'un rôle quand ce rôle l'a servie seul ou, quand la requête agit en tant que plusieurs rôles, quand une restriction de colonne d'une table que l'instruction a lue nomme le rôle. Agir en tant que « Tous » ne compte pas chaque rôle détenu comme utilisé. Le dernier usage d'une attribution est enregistré au plus une fois par jour.

Toutes les 15 minutes, le balayage de chaque organisation supprime les attributions expirées et inutilisées et inscrit chacune au journal d'administration comme `role.expired` ou `role.removed_inactive`. Là où le courrier sortant est configuré, y compris dans un déploiement à une seule organisation, le titulaire et les administrateurs de l'organisation reçoivent un e-mail `auth.role_grant_notice_days` jours (7 par défaut) avant la fin d'une attribution, et les administrateurs en reçoivent un quand l'une est supprimée ; sans courrier configuré, l'entrée du journal en fait foi. Ces avis sont envoyés quelle que soit la préférence de courrier de l'utilisateur.

### Attributions par adresse e-mail {: #grants-by-email-address }

Une attribution de rôle peut nommer une personne par son adresse e-mail plutôt que par son identifiant d'utilisateur. Chaque connexion enregistre si le fournisseur d'identité a vérifié l'adresse e-mail de la personne. Une attribution par e-mail ne se rattache qu'à un compte dont l'adresse a été vérifiée par le fournisseur d'identité lors de la connexion. Une adresse saisie par le titulaire d'un compte local, ou une adresse que le fournisseur n'a jamais vérifiée, ne correspond à personne. L'attribution attend alors comme attribution en attente jusqu'à ce qu'une personne se connecte avec cette adresse vérifiée, et elle se rattache à ce moment-là.

L'attribution va à la personne dont le fournisseur d'identité se porte garant. Une personne qui contrôle un nom d'utilisateur ne contrôle pas automatiquement les attributions adressées à l'e-mail de ce nom.


### Rôles dérivés {: #derived-roles }

Un rôle dérivé provient des attributs d'un utilisateur. L'organisation déclare quels attributs deviennent des rôles (`derived_roles`), chacun avec une description. Pour chaque attribut déclaré `a` dont la valeur `v` est fournie par les attributs de l'utilisateur, l'utilisateur détient le rôle parent `a` et son rôle de valeur `a__v` : `region = eu` donne `region` et `region__eu`. Sans valeur, il ne détient ni l'un ni l'autre.

L'enregistrement propre de l'organisation sur un membre l'emporte sur ce que fournit le fournisseur d'identité. Quand les deux nomment le même attribut, la valeur de l'organisation est utilisée et celle du fournisseur est marquée comme remplacée.

Les rôles dérivés ne portent aucun droit et ne sont jamais attribués à la main. Une restriction de colonne, un masque ou une règle de lignes les nomme exactement comme il nomme un rôle accordé ; une requête les nomme dans `X-Provisa-Role` et agit sous eux.

Sur la page Rôles, chaque attribut déclaré est un rôle parent marqué *dérivé*, avec ses rôles de valeur listés en dessous à mesure que leurs valeurs apparaissent. **+ Rôle → Dérivé d'un attribut** en déclare un. Son panneau montre l'attribut, sa description, les valeurs vues jusqu'ici et chaque masque, règle de lignes et restriction de colonne qui le nomme, lui ou l'un de ses rôles de valeur. Il n'a aucun contrôle pour l'accorder. La description d'un rôle de valeur est générée : « Détenu quand l'attribut region de l'utilisateur vaut eu ».

Déclarez-les dans la configuration sous forme de liste :

```yaml
derived_roles:
- attribute: region
  description: The subsidiary a member works for; region__eu marks EU staff.
```

Pensez à un JWT : ses claims sont des faits sur la personne. Les rôles dérivés transforment des faits choisis en rôles, de sorte qu'une restriction de colonne peut les viser sans créer un rôle par combinaison.

### Méta-rôles {: #meta-roles }

Lorsqu'une requête nomme plus d'un rôle, Provisa construit un méta-rôle éphémère identifié comme `meta:<ids sorted, joined by +>`. C'est un enfant unique de chaque rôle de l'ensemble nommé. Tout le pipeline s'exécute alors avec lui comme un rôle unique ordinaire.

Les droits sont l'union de ceux de chaque membre. Les filtres de lignes sont l'OR du filtre résolu de chaque membre ; si un membre qui lit une table n'a pas de filtre, le méta-rôle n'en a pas non plus. Pas de filtre signifie toutes les lignes. Un méta-rôle n'est jamais stocké, listé ni exporté. Il est reconstruit à partir de ses membres lorsque le modèle change.

Les colonnes de chaque ligne sont masquées et affichées selon les rôles dont le filtre de lignes a admis cette ligne. Parmi ces rôles, la lecture la moins restrictive de la colonne s'applique, et un rôle qui n'a pas admis la ligne ne contribue en rien à la façon dont elle est lue. Les masques s'appliquent là où la table est lue, avant toute jointure ou agrégation, de sorte qu'une agrégation lit les valeurs masquées. Les écritures sont vérifiées de la même façon : une colonne n'est écrite sur une ligne que là où un rôle détenant une restriction d'écriture sur cette colonne admet la ligne.

L'enregistrement d'audit nomme chaque rôle agissant, pas l'identifiant du méta-rôle. Comme un méta-rôle n'est jamais stocké, il n'a pas de description propre. Partout où une description est affichée, c'est celle de ses membres, chaque identifiant avec la sienne.

### Descriptions {: #descriptions }

Chaque rôle et chaque règle de lignes dit à quoi il sert. Une revue d'accès lit qui peut voir quoi et pourquoi. Un rôle ou une règle que personne ne sait expliquer est un rôle que personne ne peut revoir ; la description est donc obligatoire. Un rôle, un rôle parent dérivé ou une règle de lignes dont la description est vide est refusé par le chargement de la configuration, l'API d'administration et l'UI, avec la raison. Les listes Rôles et Règles de lignes montrent chaque description, et leurs panneaux de détail la montrent et la modifient.

Un rôle a une seule description, pas une par domaine. Un rôle général qui ne décrit pas ses responsabilités dans un domaine particulier signifie que ce domaine a besoin de son propre rôle, généralement un enfant du rôle général, qui hérite de ses droits et décrit ce qu'il y fait.

### Comment une requête nomme des rôles {: #how-a-request-names-roles }

Un client envoie un rôle, ou un ensemble séparé par des virgules, dans `X-Provisa-Role`. Chaque rôle nommé doit être détenu. Un rôle qui n'est pas attribué à l'identité est refusé nommément.

Les droits et les données ne suivent que les rôles sous lesquels agit la requête. Détenir un rôle n'est pas agir sous lui. Un rôle est ce rôle ; deux ou plus agissent sous leur méta-rôle. Un rôle agissant qui apporterait avec lui les droits de chaque rôle détenu ne signifierait rien ; une requête obtient donc le moindre privilège, et l'enregistrement d'audit nomme exactement ce qui a agi.

Les rôles dérivés nommés entrent comme qualificatifs. Un qualificatif n'a ni droits, ni accès aux domaines, ni masques, ni filtres de lignes propres, il n'est donc pas membre des droits du méta-rôle. Comme membre sans masques, il démasquerait chaque colonne, et comme membre qui ne lit aucune table, il mettrait fin à tout OR de filtres de lignes. Il n'entre que dans les listes de rôles. Une restriction de colonne ou une entrée de masque qui nomme `region__eu` atteint une requête qui nomme ce qualificatif à côté d'un rôle accordé.

Un client MCP n'agit jamais au-delà des rôles qui lui ont été donnés. Un client distant ne nomme que des rôles que détient le principal de son jeton. Un client local en stdio ne nomme que des rôles de l'ensemble fixé dans `mcp.role` (`PROVISA_MCP_ROLE`), et agit comme cet ensemble lorsqu'il n'en nomme aucun ; tout autre rôle est refusé par son nom. Un client local agit pour le principal nommé dans `mcp.principal` (`PROVISA_MCP_PRINCIPAL`), l'identifiant utilisateur que porte le jeton de connexion de cette personne : ses droits restreignent le rôle fixé exactement comme ils restreignent les requêtes de la même personne sur tout autre client. Un serveur MCP local dont la configuration ne nomme aucun principal refuse chaque appel en nommant le réglage ; un serveur qui nomme un principal absent de l'organisation refuse lui aussi chaque appel.

Un client MCP demande sous quel rôle il agit avec l'outil MCP `describe_role`. La réponse est ce rôle et ce à quoi il sert (un méta-rôle avec chacun de ses membres), ainsi que les rôles vers lesquels le client peut basculer, chacun avec sa description. Elle ne contient jamais de règle de lignes, de masque, de restriction de colonne ni de condition. Provisa ne dit jamais à un client pourquoi un résultat a été restreint, et un résultat ne porte aucun indicateur « filtré », car les données d'un rôle sont toute sa vue, et une raison pour ce qui manque inviterait à le sonder.

### Ce que signifie `+` {: #what-means }

`+` apparaît à deux endroits, avec un sens différent dans chacun.

**Dans une entrée de restriction.** `analyst+region__eu` dans une liste `visible_to` ou `to` signifie que le lecteur les détient tous : `analyst` ET `region__eu` à la fois. Une entrée qui n'est pas un composé est un rôle unique. Entre les entrées d'une liste, la règle est n'importe laquelle : un lecteur passe la restriction s'il détient une entrée quelconque.

**Dans un identifiant de méta-rôle.** `meta:analyst+engineer` est l'identifiant du serveur pour le méta-rôle de l'ensemble {analyst, engineer}. Ses droits sont l'union des deux. Un client ne nomme jamais directement l'identifiant du méta-rôle ; il nomme les rôles qu'il détient, et le serveur construit le méta-rôle.

### Règles de colonne ABAC en simple RBAC {: #abac-column-rules-as-plain-rbac }

Une politique fondée sur les attributs demande : « cet utilisateur, avec ces attributs, peut-il voir cette colonne ? » RBAC demande : « quels rôles peuvent voir cette colonne ? » Les entrées composées et les rôles dérivés en font la même question.

« Démasquer cet e-mail uniquement pour un analyste dans l'UE » est une entrée de masque `{to: [analyst+region__eu], mask: null}`. Tout lecteur qui détient à la fois le rôle `analyst` et le rôle dérivé `region__eu` lit la colonne non masquée, sans langage de politique et sans rôle par combinaison.

Le compromis est le calcul plutôt que l'énumération. Un petit catalogue de rôles réduit la maintenance, mais « qui peut voir cet e-mail de l'UE ? » devient une réponse calculée. Les entrées composées sont évaluées contre les attributions et les claims de chaque utilisateur. Provisa peut répondre dans les deux sens parce que le modèle est une seule définition. La vérification d'accès de l'éditeur de colonnes (`POST /admin/masks/check`) exécute cette évaluation pour un ensemble de rôles choisi.

### Avantages {: #benefits }

- Une règle de colonne ABAC devient une entrée de restriction de colonne RBAC.
- Un petit catalogue de rôles au lieu d'un rôle par combinaison.
- Une seule définition qui coordonne les règles de chaque région.
- Le moindre privilège et un enregistrement d'audit exact par requête.

### Bonnes pratiques {: #best-practices }

- Gardez le catalogue de rôles aussi petit que l'organisation le permet.
- Héritez au sein d'un axe (ancienneté, niveau d'habilitation). Composez entre axes indépendants (rôle + région, rôle + service).
- Placez en premier les entrées de masque les plus spécifiques. Une entrée antérieure l'emporte même lorsque le lecteur en détient une ultérieure.
- Vérifiez l'accès effectif avec `POST /admin/masks/check` avant de déployer une combinaison en production.

## Modèle de permissions des colonnes {: #column-permission-model }

Chaque colonne a un modèle de permissions qui contrôle l'accès en lecture, en écriture et le masquage par rôle.

### Visibilité à trois niveaux {: #three-tier-visibility }

| Niveau | Condition | Résultat |
| ------ | ----------- | -------- |
| **Masquée à la vue** | Rôle absent de `visible_to` | Colonne absente du schéma et du catalogue |
| **Masquée** | Rôle dans `visible_to` ; la première entrée de masque qu'il détient a un `mask`, ou la colonne a des masques et il n'en détient aucune | Colonne visible, valeur remplacée en sortie |
| **Non masquée** | Rôle dans `visible_to` ; la première entrée de masque qu'il détient n'a pas de `mask`, ou la colonne n'a pas de masque | Accès complet en lecture |

### Colonnes publiques {: #public-columns }

Chaque colonne a un `scope`, défini dans le fichier du modèle, l'API d'administration ou la page Tables. La portée dit jusqu'où une colonne s'étend au-delà du domaine de sa table, et `visible_to` seul dit qui la lit. Dans chaque portée, un `visible_to` vide signifie aucun rôle. Un éditeur de table peut restreindre la portée d'une colonne. L'élargir sert la colonne à davantage de rôles : il requiert donc le droit que requiert un changement de restriction de colonne. Une colonne en cours d'enregistrement est comparée à `domain`, donc l'enregistrer en `public` est un élargissement. Sur une colonne portant une étiquette sensible, tout changement de portée requiert le droit de gouverner les données sensibles. Un changement refusé nomme la colonne et le droit.

| Portée | Servie à |
| ------- | ----------- |
| `domain` (par défaut) | Les rôles qui atteignent le domaine de la table, selon `visible_to`. En dehors du domaine, la colonne n'existe pas. |
| `listed` | Les mêmes rôles. Chaque rôle de l'organisation voit aussi le nom de la table et le nom de la colonne dans le catalogue, et rien d'autre à son sujet. |
| `public` | Les mêmes rôles, et aussi les rôles qui n'atteignent pas le domaine de la table, selon `visible_to`. Chaque rôle de l'organisation voit les noms et les descriptions. |

Publier une colonne retire la condition de domaine pour cette colonne et rien d'autre :

- Un rôle hors du domaine se voit servir la table avec ses seules colonnes publiques. Les autres colonnes de la table, et les tables qui ne publient rien, restent hors de son schéma, de son catalogue et de son SQL.
- Le propre `visible_to` de la colonne décide toujours qui : une colonne publique restreinte à un rôle n'est publique que pour ce rôle.
- Les masques, les filtres de lignes, les limites de lignes et la garde des relations s'appliquent comme à l'intérieur du domaine. Sans filtre de lignes pour le rôle, les colonnes publiées sont lues sans filtre ; un filtre de lignes sur la table ou son domaine s'applique toujours.
- Une relation est servie lorsque les colonnes de ses deux extrémités le sont.
- Une colonne de paramètre d'une table d'API (un argument de chemin ou de requête) n'est pas une donnée et ne publie rien.

La règle est la même sur chaque surface, car chacune lit le schéma compilé du rôle : GraphQL, SQL (HTTP, pgwire, Flight, JDBC), Cypher et Bolt, gRPC, REST et JSON:API, les catalogues Flight et MCP et les listes d'administration. Une portée qui n'est pas l'une des trois valeurs est refusée à l'enregistrement d'une colonne.

### Restrictions d'écriture {: #write-restrictions }

La lecture d'une colonne est contrôlée par sa restriction de colonne (`visible_to`). La restriction est une liste d'autorisation, et une liste qui ne nomme aucun rôle signifie qu'aucun rôle ne peut lire la colonne. Enregistrer une table place le rôle qui l'enregistre et les rôles de lecture par défaut de votre organisation dans le `visible_to` de chaque colonne. Les rôles de lecture par défaut sont un réglage de l'organisation, Viewer sauf si vous en choisissez d'autres, et le modifier ne réécrit jamais une colonne déjà enregistrée. L'écriture est contrôlée par table avec `write_grants`. Une table n'a aucune autorisation par défaut, donc aucun rôle ne peut y écrire.

Une restriction d'écriture indique ce qu'un rôle peut écrire dans une table par une opération (`insert`, `update` ou `delete`) :

| Champ | Rôle |
| ------- | --------- |
| `columns` | Les colonnes qu'un `INSERT` peut lister ou qu'un `UPDATE` peut définir |
| `rows` | Les lignes qu'un `UPDATE` ou un `DELETE` peut toucher (un prédicat SQL) |
| `check` | Ce que doit satisfaire chaque ligne qu'écrit un `INSERT` ou que laisse un `UPDATE` (un prédicat SQL) |
| `presets` | Colonnes que l'autorisation définit elle-même, à partir d'une variable de session, d'un littéral ou de l'instant de l'écriture. L'instruction ne peut pas les fournir. |

Si vous omettez `rows` ou `check`, l'autorisation prend le filtre de lignes en lecture du rôle sur la table, de sorte qu'un rôle écrit les lignes qu'il lit. `"TRUE"` signifie toutes les lignes.

Une seule admission décide de chaque écriture sur chaque surface, dans cet ordre : le rôle détient le droit `write` ; il détient une autorisation pour l'opération sur la table ; chaque colonne qu'écrit l'instruction figure dans l'autorisation ; les presets sont ajoutés ; `rows` est combiné par AND dans le `WHERE` ; et `check` est évalué sur les nouvelles lignes avant que quoi que ce soit soit envoyé à la source. Un refus nomme la table, le rôle et l'opération.

Une écriture que la restriction admet exige encore le droit de la personne sur la table et sur chaque colonne qu'elle nomme, et est refusée sinon.

Les instructions plus larges demandent des autorisations plus larges. `TRUNCATE` demande une autorisation `delete` sur toutes les lignes. `MERGE` demande une autorisation `insert` et une autorisation `update` sur toutes les lignes. `INSERT ... ON CONFLICT DO UPDATE` demande une autorisation `update` sur toutes les lignes, sans presets. `COPY` demande une autorisation `insert` sans presets.

GraphQL propose à chaque rôle un champ de mutation pour exactement les opérations pour lesquelles il détient des autorisations, avec les colonnes de l'autorisation. Un rôle enfant hérite des autorisations de son parent, les siennes d'abord. Un méta-rôle détient le repli des autorisations de ses membres : l'union des colonnes, le OR de `rows` et de `check`, et seulement les presets que partagent tous les membres. Dans l'interface d'administration, la section **Écritures** d'une table liste et modifie ses autorisations.

### Exemple {: #example }

```yaml
tables:
  - source_id: hr-pg
    domain_id: people
    schema: public
    table: employees
    columns:
      - name: id
        visible_to: [hr, viewer]      # every role built on viewer can read
      - name: email
        visible_to: [admin, analyst, viewer]
        masks:
          - to: [admin]               # admin sees raw value (no mask)
          - mask: {type: regex, pattern: "(.).*@", replace: "$1***@"}  # every other reader sees it masked
      - name: salary
        visible_to: [admin, hr]
        masks:
          - to: [admin, hr]           # admin and hr see real value
          - mask: {type: constant, value: 0}  # every other reader sees 0
      - name: created_at
        visible_to: [hr, viewer]      # every role built on viewer can read
    write_grants:
      - role: admin
        operation: update
        columns: [email]
        rows: "TRUE"
      - role: hr
        operation: update
        columns: [salary]
      - role: hr
        operation: insert
        columns: [email, salary]
        presets:
          - {column: created_at, source: now}
```

Dans cet exemple :

- `email` : admin voit `alice@example.com` et peut le mettre à jour sur n'importe quelle ligne ; analyst et viewer voient `a***@example.com` et ne peuvent pas écrire
- `salary` : admin et hr voient la valeur réelle ; hr peut la mettre à jour sur les lignes que hr peut lire, car l'autorisation n'indique pas de `rows` ; tout autre rôle visible voit `0`
- `created_at` : chaque rôle construit sur viewer peut le lire, aucun rôle ne le fournit, et un insert de hr le définit à l'instant de l'écriture

## Autorisation des mutations {: #mutation-authorization }

Une mutation enregistrée (GraphQL distant, OpenAPI, gRPC, Hasura) passe deux contrôles. Le rôle doit détenir la capacité globale `write`, et la commande doit lui être attribuée par `visible_to` ; une liste vide ne l'attribue à aucun rôle. Une commande n'a pas de liste `writable_by`, et la configuration en refuse une en la nommant.

C'est son contrat qui décide si une opération est une écriture, pas ce qu'en dit l'appelant. Un `SELECT` qui appelle une fonction de type mutation est traité comme une écriture et passe les mêmes deux contrôles : impossible de lancer une mutation en la déguisant en lecture. Marquer une mutation comme sûre en lecture exige la capacité `access_config` et est consigné comme une décision de gouvernance. Aucune requête ne peut s'en exempter.

## Visibilité du schéma {: #schema-visibility }

Chaque rôle a son propre schéma GraphQL. Seules les tables des domaines de son `domain_access` y figurent (`"*"` les désigne tous), et une colonne absente de `visible_to` pour ce rôle est absente du SDL aussi. Ce que le rôle ne peut pas lire, il ne le voit pas.

## Sécurité au niveau des lignes (RLS) {: #row-level-security-rls }

Un filtre de lignes est un prédicat `WHERE` pour une table et un rôle, ajouté après la compilation et avant l'exécution.

```yaml
rls_rules:
  - table_id: orders
    role_id: analyst
    filter: "region = current_setting('provisa.user_region')"
    description: Analysts read only their own region's orders.
```

Le filtre est ajouté par AND à la clause `WHERE` de la requête, pour les lectures comme pour `UPDATE` et `DELETE`.

### Les droits d'une règle {: #a-rules-rights }

Chaque règle contient un prédicat et un ensemble de `rights`, parmi `R`, `U` et `D`, les trois choses qu'on peut faire à une ligne existante. Une règle qui n'en indique aucun est une règle `R`. Un droit figure dans au plus une règle d'un rôle sur une table, un domaine, un tag ou une action, et un enregistrement qui le place dans une seconde est refusé en le nommant, quelle que soit la voie par laquelle il est arrivé. Deux règles peuvent partager un prédicat.

```yaml
rls_rules:
  - table_id: orders
    role_id: analyst
    rights: [U, D]
    filter: "owner_role IN (current_setting('provisa.acting_roles'))"
    description: Analysts update only the orders their own role owns.
```

Une règle ne fait que restreindre. Le R ou RW du rôle sur le modèle est le plafond, et RW inclut la création, qui n'a pas de ligne à restreindre. Chaque droit se résout en un prédicat simple : une lecture reste donc un filtre poussé vers la source. Les lectures ne compilent que les règles `R`. La règle `U` d'un rôle est combinée par AND dans son `UPDATE`, et sa règle `D` dans son `DELETE`, à côté de sa restriction d'écriture. Une règle `U` ou `D` sur un rôle qui n'a que R ne fait rien. Un rôle sans règle pour un droit l'exerce sur toutes les lignes que son autorisation permet : une règle `U` ne restreint donc pas une suppression. Une règle de domaine et une règle de tag atteignent leurs tables comme une règle `R`, et un rôle enfant reprend les règles de ses parents pour le même droit. Les lignes d'une action ne sont que lues, donc la règle d'une action ne contient que `R`. Un `TRUNCATE`, un `MERGE` et un `INSERT ... ON CONFLICT DO UPDATE` ne peuvent pas porter de règle `U` ou `D` : un rôle qui en a une se les voit refuser en les nommant.

Les objets sémantiques sont aussi des modèles. Les tables de modèle du domaine meta et les `_terms` du domaine d'ontologie acceptent des règles `U` et `D`, et le magasin du modèle les applique à chaque écriture de l'un d'eux, quelle que soit la voie par laquelle elle est arrivée : GraphQL, REST ou MCP. L'écriture est refusée en la nommant quand une ligne qu'elle touche est hors de la règle, et elle n'écrit rien. Un contrat appartient à son produit : l'enregistrer est donc soumis à la règle sur `data_products`. Les colonnes d'une règle sont celles du modèle, et une colonne que seule sa vue `*_meta` ou `*_ontology` contient est lue depuis la vue. Seule une personne est restreinte : un chargement de configuration, une reconstruction, un déploiement et le planificateur n'ont aucune personne agissante, et aucune règle ne les retient.

Un produit de données est modifié par un administrateur de l'organisation, qui détient `data_product_rw` sans règle `U` ni `D`, ou par son propriétaire. Personne n'écrit de règle pour posséder un produit. Nommer un rôle dans le champ Propriétaire d'un produit donne à ce rôle `data_product_rw` avec des règles `U` et `D` qui lisent `owner_role IN (current_setting('provisa.acting_roles'))`, et un enfant du rôle reçoit la même chose. Elles sont déduites des champs Propriétaire, pas stockées : Sécurité ne les montre ni ne les modifie, et le champ Propriétaire est le moyen de les changer. Un rôle qui ne possède plus aucun produit ne détient aucune autorisation. Ce n'est que le comportement par défaut. Un administrateur de l'organisation peut donner à un rôle propre `data_product_rw` sans règle, ou avec une règle sur `domain_id`. Un rôle qui détient ainsi `data_product_rw` garde son autorisation et ses propres règles quand il est nommé propriétaire.

Un filtre lit la requête par `current_setting('provisa.<name>')`. La requête lie `user_id` à partir de l'identité connectée, `role` à partir du rôle agissant, `acting_roles` avec les rôles sous lesquels elle agit, et chaque claim scalaire du jeton, en minuscules et avec des tirets bas à la place des tirets. `provisa.user_id` est toujours l'identité connectée, et aucun claim ne peut la remplacer.

Une requête peut agir sous plusieurs rôles, donc `acting_roles` contient plusieurs valeurs. Lisez-le comme un membre d'une liste `IN`, `owner_role IN (current_setting('provisa.acting_roles'))`, et il se développe en une valeur par rôle. Partout ailleurs, ce sont les identifiants de rôle joints par des virgules. Il contient les rôles sous lesquels on agit et leurs ancêtres : une règle qui nomme un rôle propriétaire admet donc un enfant de ce rôle.

Les variables de session de Hasura gardent leur nom. `X-Hasura-User-Id` est `hasura_user_id`, lu dans le claim `x-hasura-user-id` du jeton (au premier niveau ou dans l'objet de claims de Hasura, par exemple `https://hasura.io/jwt/claims`) ou dans l'attribut `hasura_user_id` enregistré pour le membre. Un filtre Hasura importé sur `X-Hasura-User-Id` lit donc `provisa.hasura_user_id`.

Sous les valeurs de la requête se trouvent les `session_vars` configurées du rôle, que la requête remplace. Un rôle qui hérite prend les constantes de ses ancêtres sous les siennes, le rôle le plus proche l'emportant pour chaque nom. `user_id`, `role`, `acting_roles`, `region` et `org` viennent de la requête ou du nœud et ne peuvent pas être configurés comme constantes. En mode non sécurisé, un en-tête `x-provisa-session-<name>` lie `<name>`. Une variable liée nulle part vaut NULL, et un filtre sur elle ne correspond à aucune ligne.

Une constante de rôle fonctionne à l'inverse d'un rôle dérivé. Un rôle dérivé transforme en rôle une valeur que détient un membre. Une constante de rôle donne une valeur à chaque requête faite sous ce rôle, et une règle de lignes la lit comme elle lit un claim. La constante peut être une référence `${env:NAME}` ou `${secret:NAME}`, résolue par le même résolveur que toute autre référence quand une requête l'utilise. Le modèle garde la référence, jamais la valeur, et une référence qui ne se résout en rien fait échouer la requête en nommant la constante. Une fois résolue, la valeur fait partie de la requête : les enregistrements propres à Provisa sont couverts par l'expurgation centrale, mais les journaux propres d'une source fédérée échappent à Provisa.

## Masquage au niveau des colonnes {: #column-level-masking }

Le masquage est défini comme une liste ordonnée sur chaque colonne. La première entrée que détient le lecteur décide de ce qu'il voit.

| Type de masque | Types de colonne pris en charge | Expression SQL |
| ----------- | ----------------------- | --------------- |
| `regex` | Chaîne (varchar, char, text) | `REGEXP_REPLACE(col, pattern, replace)` |
| `constant` | Tout | Valeur littérale (`NULL`, `0`, une chaîne personnalisée) |
| `truncate` | Date/Horodatage | `DATE_TRUNC(precision, col)` |

Chaque entrée a une liste `to` qui nomme les lecteurs qu'elle vise, et un `mask` facultatif. Une entrée sans `mask` signifie non masqué pour ces lecteurs. La dernière entrée de la liste peut omettre `to` : elle vaut pour tout autre lecteur, et une liste contient au plus une telle entrée.

L'expression de masque est poussée dans la projection SQL SELECT. La base de données renvoie la valeur masquée ; les données non masquées ne traversent jamais le réseau pour les rôles masqués. Les colonnes masquées sont aussi bloquées dans les clauses `WHERE` et `HAVING` (garde des prédicats de la couche 5) pour empêcher de déduire des valeurs par filtrage.

**Un masque couvre tous les noms de la colonne, pas une colonne liée.** Une colonne lue par son alias ou par son nom physique est masquée de la même façon. Un masque ne cache pas une clé qu'une relation approuvée joint à une colonne que le rôle peut voir, car la jointure compare les valeurs réelles, donc la colonne liée montre ce que contient la clé masquée. Masquez aussi la colonne liée, ou n'approuvez pas la relation pour ce rôle.

**Aucune entrée détenue signifie entièrement masqué.** Dès qu'une colonne a un masque, un lecteur qui ne détient aucune entrée la lit entièrement masquée : `****` pour une colonne de texte, `NULL` pour tout autre type. Le non-masqué n'est donné que par une entrée. Pour que les lecteurs que la liste ne nomme pas lisent sans masque, terminez-la par une entrée sans `to` et sans `mask`, écrite explicitement. Une colonne sans masque n'est pas concernée.

**Une entrée qu'aucun lecteur n'atteint est refusée.** L'enregistrement d'une liste de masques qui en contient une est refusé avec `You have defined a mask that is not reachable: ` suivi des entrées inaccessibles, chacune nommée par ses rôles. Cela vaut pour l'interface d'administration, l'API d'administration et le chargement d'une configuration.

**Refuser par l'ordre.** Une entrée antérieure l'emporte même lorsque le lecteur en détient aussi une ultérieure plus permissive. Pour que les prestataires voient toujours un salaire masqué quels que soient leurs autres rôles, placez l'entrée des prestataires avant l'entrée non masquée. Un rôle ne perd jamais ce qu'il hérite de son parent, mais une entrée de masque placée plus tôt dans la liste s'applique en premier.

**Méta-rôles.** La chaîne d'un méta-rôle comprend les rôles de chaque membre, leurs ancêtres et tout rôle dérivé nommé. Une entrée qui nomme n'importe quel membre atteint le méta-rôle. Une entrée placée avant, détenue par un autre membre, s'applique toujours en premier.

**Vérifier l'accès.** `POST /admin/masks/check` accepte une liste de masques et un ensemble facultatif de rôles, et renvoie l'entrée qui s'applique pour ces rôles ainsi que les entrées qu'aucun lecteur ne peut atteindre. Protégé par `masking_config`.

```yaml
# email column: analyst+region__eu sees raw; every other reader sees it masked
masks:
  - to: [analyst+region__eu]          # composite: analyst AND in EU region
  - mask: {type: regex, pattern: "(.).*@", replace: "$1***@"}  # every other reader

# hire_date column: hr sees raw; every other reader sees the year only
masks:
  - to: [hr]
  - mask: {type: truncate, precision: year}
```

## Gouvernance des réponses d'actions {: #governing-action-responses }

Ce que renvoie une fonction suivie ou un webhook est gouverné comme les lignes d'une table. Provisa lie les lignes renvoyées en une relation dont les colonnes sont la sortie déclarée de l'action : `output_columns` pour une fonction, `inline_return_type` pour un webhook, ou les propriétés d'objet du `return_schema` de type tableau d'une fonction. Cette relation passe ensuite par la même étape de gouvernance que toute lecture de table, sur une CTE VALUES contenant les lignes : la sécurité des lignes, le masquage et la visibilité ne sont pas réimplémentés pour les actions.

Trois règles s'appliquent, dans le même ordre que pour une table :

- **Filtre de lignes.** La règle RLS du rôle enregistrée pour l'action sous son nom (`upsertRlsRule` avec `actionName`), ou la règle du domaine de l'action quand celle-ci n'en a pas. Le prédicat est vérifié par rapport au contrat à l'enregistrement, comme une règle de table.
- **Restrictions de colonne.** Une colonne du contrat qui déclare `visible_to` disparaît pour tout rôle que la liste n'inclut pas. Une colonne qui n'en déclare pas fait partie de la forme publique de l'action et reste.
- **Masques.** Une colonne du contrat porte `masks`, la même liste ordonnée qu'une colonne de table.

L'héritage des rôles résout la chaîne pour les trois. Si une réponse renvoie une colonne hors de son contrat déclaré, l'appel échoue avec une erreur 502, si bien que rien ne passe sans gouvernance. Une action qui ne déclare aucune colonne renvoie un scalaire, qui n'a rien à lier, et il est rendu tel quel. L'invocation de test de l'administration indique quels filtres, exclusions et masques se sont appliqués, et l'instruction gouvernée est écrite dans le journal d'audit des requêtes.

## Échantillonnage {: #sampling }

Chaque rôle reçoit un échantillon des résultats, 100 lignes par défaut, sauf s'il détient la capacité `full_results`. La taille se règle avec `server.limits.default_row_limit` ou la variable d'environnement `PROVISA_DEFAULT_ROW_LIMIT`.

## Journalisation d'audit {: #audit-logging }

Chaque requête qui touche un actif d'un domaine est écrite dans `query_audit_log`. Le journal appartient à l'organisation. Le registre propre de la plateforme, avec organisations, utilisateurs et invitations, ne contient aucune entrée d'audit. Le journal de chaque organisation est une table de son schéma, dans le stockage que l'organisation désigne pour ses enregistrements dans chaque région qu'elle choisit. Une organisation sans région le garde dans la base de données du plan de contrôle du déploiement, à côté de son modèle.

Une ligne consigne `tenant_id` (l'organisation), `user_id`, `role_id`, un hachage SHA-256 du texte de la requête, le texte lui-même (chiffré), `table_ids` et `table_names`, `source`, `status_code`, `duration_ms`, la route et le nombre de lignes, ce qui a été appliqué à l'instruction, et `logged_at`. Le texte est chiffré avec la clé de l'organisation si elle en a défini une, sinon avec celle du déploiement. Un déploiement sans fournisseur de chiffrement le stocke en clair. Dans tous les cas, il n'apparaît jamais dans les tables d'exploitation interrogeables et n'est déchiffré que pour les lectures d'administration autorisées.

Le journal n'accepte que des ajouts, au niveau de la base elle-même : des règles PostgreSQL rendent `DELETE` et `UPDATE` sur `query_audit_log` sans effet. Deux index, `(tenant_id, logged_at)` et `(user_id, logged_at)`, rendent rapides les requêtes de conformité par organisation et par utilisateur sur une période.

### Quand un enregistrement ne peut pas être sauvegardé {: #when-a-record-cannot-be-saved }

Le paramètre `audit.failure_level` dit ce que fait une instruction quand son enregistrement d'audit ne peut pas être sauvegardé. Il se trouve dans la carte Sécurité de la page des paramètres, dans l'API des paramètres et dans le fichier de configuration sous `audit.failure_level` (`PROVISA_AUDIT_FAILURE_LEVEL` dans l'environnement). Seul un administrateur de la plateforme peut le modifier. Chaque modification faite à cet endroit est consignée dans l'historique d'administration, de même qu'un changement de niveau qui vient du mode de sécurité ou d'une configuration téléversée.

| | Au mieux (par défaut) | Garanti |
|---|---|---|
| Quand l'enregistrement est créé | À la fin de l'instruction, en mémoire. Un processus d'écriture en arrière-plan le sauvegarde, en général en un vingtième de seconde. | Avant l'exécution de l'instruction. Qui, quoi et quand sont sauvegardés, et la requête attend que ce soit fait. Le résultat (statut, lignes, durée) suit en arrière-plan. |
| Le stockage d'audit est en panne | Les instructions continuent de s'exécuter. Jusqu'à 10 000 enregistrements du journal de chaque organisation attendent dans la mémoire de chaque worker ; les suivants sont abandonnés et comptés. | Les instructions sont refusées immédiatement avec l'erreur `query.audit_unavailable`. Elles s'exécutent de nouveau dès le retour du stockage. |
| Comment vous l'apprenez | Une erreur dans le journal du serveur, la métrique `provisa.audit.records_dropped` et un avertissement dans `/health` et dans la vue d'ensemble d'administration. Au retour du stockage, le journal reçoit une entrée de lacune : quand la lacune a commencé et fini, et combien d'enregistrements manquent. | Une erreur dans le journal du serveur, la métrique `provisa.audit.statements_refused` et un avertissement dans `/health` et dans la vue d'ensemble d'administration. |
| Un serveur est arrêté ou redémarré proprement | Provisa écrit d'abord ce qui est en mémoire. Si le stockage est toujours en panne, le nombre d'enregistrements manquants et les refus d'accès non sauvegardés sont conservés dans le dossier de données du serveur. Ils sont écrits après le redémarrage, dès que l'organisation est utilisée. | De même, pour les résultats qui n'ont pas pu être sauvegardés. Le démarrage d'une instruction qui s'est exécutée n'attend jamais en mémoire. |
| Un processus serveur est tué | Les enregistrements encore en mémoire sont perdus, tout comme son décompte des enregistrements abandonnés. Aucune entrée de lacune ne le signale. | Toute instruction qui s'est exécutée est dans le journal. Celle dont le résultat n'a pas été sauvegardé indique « résultat inconnu ». |

Les deux niveaux couvrent les lectures, les écritures, chaque instruction d'une requête qui en contient plusieurs et les réponses servies depuis le cache, sur tous les protocoles.

Le niveau Garanti ajoute à chaque instruction la durée d'un commit. Les instructions qui arrivent ensemble partagent un commit. Quand le stockage se bloque au lieu d'échouer, les premières instructions attendent jusqu'à 6 secondes avant d'être refusées, et les suivantes sont refusées immédiatement. Provisa demande une fois par seconde à un stockage en panne s'il accepte de nouveau des enregistrements, et l'avertissement disparaît quand c'est le cas. Le stockage de chaque organisation est jugé séparément, si bien qu'un stockage bloqué ne refuse que les instructions de sa propre organisation. Les résultats, les refus d'accès et les entrées de lacune sont séparés de la même façon : le journal de chaque organisation a sa propre file d'attente et son propre processus d'écriture en arrière-plan. Un appel à un stockage qui ne répond jamais est interrompu après 30 secondes, avec sa connexion, puis retenté. S'il a été interrompu pendant le commit, Provisa demande d'abord au stockage si le commit a eu lieu, de sorte qu'aucun enregistrement n'est sauvegardé deux fois. Tant que le stockage n'a pas terminé ce commit, rien d'autre n'est écrit dans ce journal.

Un enregistrement nomme aussi l'étape de son environnement, que détient le plan de contrôle. Un journal qu'une région conserve dans un stockage à elle a donc aussi besoin du plan de contrôle. Tant que le plan de contrôle est indisponible, ses enregistrements attendent, puis sont abandonnés et comptés, comme lorsque le stockage lui-même est en panne.

Sauvegardé signifie validé par un commit dans la base de données qui contient le journal d'audit de l'organisation. Un enregistrement validé est aussi durable que le permet la configuration de cette base : un serveur PostgreSQL avec `synchronous_commit` désactivé, ou une réplique promue avant d'avoir reçu le commit, peut le perdre.

Au niveau Garanti, le journal conserve une instruction en deux lignes qui partagent un identifiant : son démarrage dans `query_audit_start` et son résultat dans `query_audit_log`. Aucune des deux lignes n'est jamais modifiée, le journal n'accepte donc toujours que des ajouts. Les tables d'exploitation `query_audit_log` et `queries` les joignent pour vous. Leur colonne `outcome` indique `recorded`, ou `unknown` pour une instruction dont le résultat n'est pas dans le journal : elle s'exécute encore, ou son processus s'est terminé avant. Les entrées de lacune sont dans la table d'exploitation `query_audit_gap`.

Quelques instructions peuvent figurer dans le journal sans s'être exécutées. Quand une requête abandonne pendant la sauvegarde de son démarrage, le résultat est le refus, avec le statut 503. Quand une requête abandonne avant cela, le journal n'a pas de démarrage. Une requête peut aussi échouer entre son démarrage et la source. Un tel démarrage a un résultat quand Provisa a pu dire comment il s'est terminé, et indique `unknown` sinon. Il en va de même pour un démarrage dont le stockage n'a jamais confirmé le commit.

Le mode haute sécurité implique le niveau Garanti. Le niveau y est Garanti quand aucun n'a été défini, et un niveau Au mieux explicite est refusé en étant nommé. Le niveau Garanti a besoin que le journal d'audit des requêtes soit activé ; désactiver `audit.query_log` est donc refusé tant que le niveau est Garanti. La même vérification s'applique sur chaque page et dans une configuration téléversée. Le mode change au redémarrage et le niveau immédiatement, si bien que le mode haute sécurité ne fonctionne jamais au niveau Au mieux entre les deux. Cela vaut aussi dans une flotte : un serveur qui fonctionne encore en haute sécurité reste au niveau Garanti jusqu'à son redémarrage, quoi qui ait été sauvegardé depuis. Pour quitter ce mode quand le niveau est défini sur Garanti, changez le mode, redémarrez, puis abaissez le niveau.

Les refus d'accès, et le SQL moteur qu'exécute un administrateur, ne sont abandonnés à aucun des deux niveaux. Tant que la file d'attente est pleine, leur requête attend. Si elle échoue ensuite, l'enregistrement est compté dans l'entrée de lacune, et le journal dit donc qu'il manque quelque chose. Ceux qui sont encore en mémoire quand un serveur s'arrête alors que le stockage est en panne sont conservés en entier dans le dossier de données du serveur et écrits plus tard dans le journal, si bien qu'aucune entrée de lacune ne les compte. Au niveau Garanti, le SQL moteur d'un administrateur est consigné avant de s'exécuter, comme toute autre instruction, et son résultat n'attend rien. Les décomptes d'utilisation de Provisa sont tenus à part du journal. L'échec de leur sauvegarde n'arrête aucune instruction.

### Ce que conserve un serveur qui s'arrête {: #what-a-stopping-server-keeps }

Un serveur qui s'arrête proprement alors qu'un stockage d'audit est en panne conserve deux choses dans le dossier `audit-gaps` de son dossier de données : le nombre d'enregistrements manquants et les refus d'accès qu'il n'a pas pu sauvegarder. Un refus est conservé sous la forme de la ligne que contiendrait le journal. Son texte est expurgé, et chiffré avec la même clé que celui du journal. Un déploiement sans fournisseur de chiffrement y conserve le texte en clair, comme le fait son journal. Seul le compte sous lequel s'exécute le serveur peut lire les fichiers.

Les fichiers sont écrits dès que le serveur reçoit l'ordre de s'arrêter, avant toute étape qui a besoin d'une base de données, puis toutes les demi-secondes tant que les enregistrements changent. Cela vaut même si une base de données est en panne ou bloquée, ou si une requête ou un abonnement ouvert retient l'arrêt. Si le serveur est tué pendant qu'il attend, les enregistrements créés depuis la dernière écriture sont perdus.

Pendant qu'il attend les requêtes ouvertes, un serveur qui s'arrête peut encore accepter des instructions. Il ne garde pas plus de leurs enregistrements en mémoire que d'habitude : les instructions au-delà sont comptées comme manquantes, et les refus d'accès attendent qu'une place se libère, comme ils le font quand la file d'attente est pleine. Les requêtes et abonnements ouverts ont 10 secondes pour se terminer, ou 5 secondes dans un bac à sable hébergé. Ceux qui sont encore ouverts à ce moment sont coupés, pour que le serveur puisse sauvegarder ses enregistrements et se terminer avant que Kubernetes ne le tue.

Un refus d'accès est compté comme manquant jusqu'à ce que son texte soit chiffré. Si le service de clés de l'organisation ne répond pas, le refus reste dans le décompte. Les enregistrements des autres organisations sont conservés malgré tout, et l'arrêt se termine quand même.

Tout serveur qui utilise le même dossier récupère les fichiers, à son démarrage puis toutes les quelques secondes. Un fichier n'est pris qu'une fois terminé le serveur qui l'a écrit, et par un seul serveur. Si un stockage revient alors que des serveurs fonctionnent, aucun redémarrage n'est nécessaire. Un fichier conservé par une version plus ancienne est inscrit lui aussi, et un fichier conservé par une version plus récente attend un serveur de cette version.

`/health` et la vue d'ensemble d'administration affichent un avertissement quand des enregistrements conservés demandent une intervention. Le journal du serveur en donne la raison :

- Le dossier ne peut pas être lu, ou rien ne peut y être écrit parce qu'il est en lecture seule ou plein. Provisa essaie à son démarrage puis toutes les quelques secondes.
- Un fichier de verrou (`.lock`) ne peut pas être ouvert, par exemple parce qu'un autre compte l'a créé. Les autres fichiers sont inscrits malgré tout.
- Un fichier est endommagé, ou son écriture a été interrompue. Il est renommé pour se terminer par `.damaged`. L'avertissement reste jusqu'à ce que vous déplaciez le fichier.
- Un fichier appartient à une organisation que ce serveur ne sert pas. Il est inscrit à la prochaine utilisation de l'organisation.

Si le compte d'une personne a été supprimé après un refus d'accès, ce refus est inscrit sous le même jeton `deleted-user-` que le reste de ses enregistrements. Les deux heures viennent de l'horloge de la base de données du plan de contrôle : un serveur dont l'horloge est décalée ne change donc rien. Si l'heure d'un refus selon cette horloge n'est pas connue, il reçoit le jeton. Quand le fichier est inscrit, tout autre enregistrement de cette personne que le serveur arrêté a sauvegardé après la suppression reçoit lui aussi le jeton.

Une suppression atteint aussi les fichiers qui attendent encore : les serveurs qui utilisent le dossier y remplacent l'identifiant de la personne, en général en une minute ou deux. Elle n'atteint pas un fichier situé dans un dossier qu'aucun serveur en marche n'utilise, un fichier conservé par une version plus récente que celle des serveurs, ni un fichier renommé pour se terminer par `.damaged` ; un tel fichier contient l'identifiant jusqu'à ce qu'un serveur l'inscrive ou que vous le supprimiez.

Un enregistrement encore dans la mémoire d'un serveur au moment où le compte est supprimé est sauvegardé sous le jeton. Celui qui était en cours de sauvegarde à ce moment reçoit le jeton quelques secondes plus tard.

Un serveur tué pendant son arrêt peut laisser une entrée de lacune qui compte quelques enregistrements de trop : ceux sauvegardés après la dernière conservation du décompte. Il en va de même pour un serveur dont le stockage n'a jamais confirmé le dernier commit. Même alors, un refus d'accès n'est inscrit qu'une fois : avant qu'un commit soit demandé, le fichier nomme sa transaction, et rien de ce que contient le fichier n'est inscrit tant que le stockage ne l'a pas terminée. Un serveur tué pendant qu'il écrit le fichier pour la première fois laisse un fichier tronqué, et ce qu'il aurait compté n'est pas connu.

Sur Kubernetes, le disque propre d'un pod disparaît avec le pod. Le chart Helm place donc le dossier sur un volume persistant (`provisa.auditGaps.volume`), activé par défaut parce que le journal d'audit des requêtes l'est. Avec une seule réplique de l'API, le volume est `ReadWriteOnce`, ce qu'offre toute classe de stockage. Avec plusieurs, le cas par défaut, il est `ReadWriteMany` et demande un stockage qui gère les verrous de fichiers entre nœuds, comme NFSv4. Si votre cluster n'a pas de telle classe de stockage, indiquez un claim ou désactivez le volume. S'il est désactivé, un pod remplacé pendant que le stockage est en panne perd le décompte et les refus d'accès non sauvegardés.

Quand une organisation ou un environnement est supprimé, les enregistrements qui attendent encore son journal sont abandonnés. Le journal du serveur le dit une fois pour chaque serveur, avec leur nombre.

### Conserver le journal {: #keeping-the-log }

Les lignes sont conservées pour toujours. Provisa n'a aucun réglage de rétention et ne purge jamais le journal, et comme `DELETE` ne fait rien, supprimer d'anciennes lignes revient pour un opérateur à supprimer ou archiver les données des tables en dehors de Provisa.

Le journal se compose de deux tables, `query_audit_log` et `query_audit_start`. Au niveau Garanti, chaque instruction a une ligne dans chacune, et le journal grandit donc environ deux fois plus vite. Archivez les deux ensemble et faites correspondre leurs lignes par `id`. Si vous archivez `query_audit_log` seule, toute instruction dont le démarrage reste en place indique « résultat inconnu » dans les rapports.

## Expurgation {: #redaction }

Ce que Provisa enregistre de son propre travail, ainsi que chaque texte d'erreur qu'il envoie à un client, passe par une liste de règles d'expurgation avant d'être écrit où que ce soit. Dans les journaux, les spans et la piste d'audit de Provisa, le texte qu'une règle reconnaît est remplacé par `[REDACTED:<rule>]`, qui nomme la règle concernée. Un client reçoit le marqueur nu `[REDACTED]`. Il ne nomme ni règle ni variable, vous ne pouvez donc pas savoir à quel secret correspond un mot que vous avez envoyé.

La liste a quatre parties :

- **Motifs intégrés.** Numéros de carte qui passent le contrôle de Luhn, numéros de sécurité sociale américains, jetons bearer, jetons d'accès Provisa, clés AWS, GCP, Azure, GitHub et Slack, jetons web signés, adresses de stockage signées, clés privées, et tout ce qui se trouve à la place d'un identifiant (voir plus bas). C'est un jeu de départ, pas une garantie.
- **Les règles du déploiement**, qui s'appliquent dans toutes les organisations. Les modifier demande le droit `platform_settings`.
- **Les règles propres à l'organisation.** Les modifier demande le droit `org_settings`.
- **La règle automatique** sur les secrets de l'organisation : chaque valeur que le magasin propre de Provisa détient pour l'organisation, chaque `${secret:NAME}` que nomment le modèle et les paramètres de l'organisation (sur n'importe quel backend de secrets), et chaque valeur `${secret:…}` ou `${user:…}` dès sa première résolution. Aucune règle n'a besoin de les nommer.

Une règle est soit une expression régulière nommée, soit une référence `${secret:NAME}` / `${env:NAME}` nommée, qui reconnaît la valeur à laquelle la référence se résout. Une référence qui ne se résout pas est journalisée en `ERROR` par son nom et affichée comme non résolue ; les autres règles continuent de s'appliquer. Les valeurs de moins de quatre caractères ne sont pas reconnues.

La façon dont un identifiant est remplacé dépend de sa nature. Provisa en décide une fois, quand il détient la valeur pour la première fois :

- **Une longue valeur aléatoire** est remplacée partout où son texte apparaît comme mot entier, y compris entre guillemets et sous forme encodée.
- **Une valeur devinable** n'est remplacée que là où se trouve un identifiant. Une valeur est devinable quand elle compte moins de huit caractères, n'est faite que de mots courants (`harvest`, `postgres`, `correct-horse-battery`), n'est faite que de chiffres, ou est égale à son propre nom d'utilisateur. Ailleurs, ce mot reste tel qu'il a été saisi, de sorte qu'un mot de passe `postgres` n'efface pas chaque mention de l'utilisateur ou de la base `postgres`.

Une valeur dont Provisa ne peut pas être sûr qu'elle est devinable, comme un mot suivi d'un nombre, est traitée comme aléatoire.

Un identifiant se trouve après le nom d'un champ de mot de passe ou de secret (`password=`, `"client_secret": "…"`, `PASSWORD '…'`), dans la partie utilisateur d'une adresse (`postgresql://user:…@host`) et dans une valeur d'autorisation Basic. Ce qui s'y trouve est remplacé sous le nom de règle `credential_field`, que Provisa détienne cette valeur ou non. Un message d'erreur ne permet donc pas de tester une supposition : `password=harvest` se lit `password=[REDACTED]` dans tous les cas. Une référence comme `${env:NAME}` y reste lisible.

Utilisez de longs mots de passe aléatoires. Un mot de passe devinable que l'erreur d'une source répète hors de ces positions est affiché.

Une règle à vous qui nomme un secret (`${secret:NAME}`) remplace la valeur de ce secret partout où elle apparaît, même devinable.

Le journal d'audit garde chaque instruction lisible. Dans une instruction SQL, seule une valeur placée là où se trouve un identifiant est remplacée : un littéral de chaîne, ou une valeur entre guillemets doubles après le champ d'un identifiant et un opérateur de liaison (`password = "x"`), que MySQL lit comme une chaîne. Les valeurs aléatoires détenues et les motifs intégrés sont aussi remplacés à l'intérieur des littéraux. Aucun commentaire ni guillemet dans une instruction ne peut masquer les tables et colonnes qu'elle a lues. Les lignes de journal, les messages d'erreur et les attributs de span qui portent du SQL sont lus par le même lecteur, si bien que chacun cache ce que cache la ligne d'audit ; une instruction dont un guillemet ou un commentaire ne se ferme jamais est aussi lue en prenant chaque guillemet comme il vient, et la valeur entre guillemets d'un identifiant est cachée dans chaque lecture.

L'identifiant d'une instruction SQL est caché là où l'instruction nomme sa position : après un mot-clé ou une clé d'option (`PASSWORD`, `IDENTIFIED BY`, `SECRET`, un paramètre à points comme `fs.azure.account.key.<account>.dfs.core.windows.net` avec un mot d'identifiant dans n'importe quelle partie), après une clé de chaîne de connexion ou d'adresse, dans une propriété de catalogue Trino dont le nom contient un mot d'identifiant (`bigquery.credentials-key`), et dans un argument de fonction de table dont la signature documentée de la fonction fait l'identifiant (ClickHouse `s3` et `remote`, `postgresql`, `mysql` et `mongodb`). Une instruction dans un corps `DO` ou une chaîne `EXECUTE` est lue de la même façon, quels que soient les guillemets du corps.

Une valeur qui n'est un identifiant que par sa place dans une liste d'arguments ou une ligne `VALUES` n'est pas cachée. C'est une limite déclarée. En voici des exemples : la clé passée à `crypt` ou `pgp_sym_encrypt`, un mot de passe inséré avec `INSERT ... VALUES`, et les arguments de `sp_addlinkedsrvlogin` et `sp_password`. Gardez de telles valeurs hors du texte des instructions : liez-les comme paramètres, ou référencez un secret.

Une instruction qui est du PostgreSQL valide, avec chaque guillemet et chaque commentaire fermé, est conservée telle que PostgreSQL la lit. Le texte que PostgreSQL lit comme faisant partie d'une chaîne ou d'un commentaire n'est pas une position d'identifiant dans la ligne d'audit, même là où le lecteur de texte brut d'une ligne de journal le cacherait. C'est une limite déclarée. Elle a une exception : une valeur entre guillemets doubles comparée au champ d'un identifiant est cachée dans toute forme de comparaison, comme une valeur entre guillemets simples, bien que PostgreSQL la lise comme un nom. Cela couvre `password = "x"`, chaque valeur de `password IN ("a", "x")`, les deux bornes de `password BETWEEN "a" AND "x"`, et une chaîne écrite à côté de la valeur, comme dans `password = 'a' "x"`.

Un identifiant avec lequel le magasin propre ou une source de votre organisation se connecte n'est reconnu que dans le texte de votre organisation. Seules les connexions avec lesquelles Provisa ouvre ses propres plans de contrôle sont reconnues dans le texte de toutes les organisations. Un appelant qui n'est connecté à aucune organisation voit ses erreurs expurgées avec les seules valeurs du déploiement, et une requête qui échoue à la validation (HTTP 422) reçoit une réponse sans l'entrée qu'elle a envoyée.

Dans un bac à sable, et sur un serveur de plusieurs organisations, les règles de votre organisation ne peuvent pas utiliser `${env:NAME}`. L'enregistrer est refusé avec `redaction.server_reference`. Utilisez plutôt `${secret:NAME}` depuis le coffre de votre organisation. L'organisation propre du déploiement conserve `${env:NAME}`.

Les motifs de votre organisation sont vérifiés à l'enregistrement. Provisa refuse un motif qui utilise une référence arrière, un lookaround, un groupe atomique, une répétition possessive ou une condition (`redaction.pattern_unsupported`). Il refuse aussi un motif qui imbrique une répétition dans une répétition non bornée, ou qui place dans une répétition non bornée des alternatives pouvant commencer par le même caractère (`redaction.pattern_backtracks`). Un motif qui se compile trop gros est refusé avec `redaction.pattern_too_large`. Les règles du déploiement gardent la syntaxe complète des expressions régulières.

À l'exécution, vos motifs passent par un moteur de correspondance qui ne fait jamais de retour arrière. Chaque recherche a une limite d'étapes qui croît avec la longueur du texte. Si un motif la dépasse, le texte entier est retenu et remplacé par le marqueur de cette règle. Provisa journalise la règle par son nom en `ERROR`, une seule fois, et `GET /admin/redaction` la liste sous `exceeded`. Le motif d'une organisation ne peut donc pas bloquer l'écriture des enregistrements d'une autre organisation.

Provisa n'a pas à connaître tous les formats sensibles. Les motifs intégrés couvrent des formes courantes ; une organisation ajoute des motifs pour ses propres formats, comme les matricules, les identifiants de compte ou les noms d'hôte internes. L'expurgation est faite au mieux : une valeur écrite sous une forme qu'aucune règle ne décrit passe telle quelle.

Les règles se trouvent sur la page **Secrets de l'organisation**, sous **Règles d'expurgation**. La page liste les motifs intégrés, les règles du déploiement (modifiables avec `platform_settings`), les règles de l'organisation, les secrets de la règle automatique par leur nom uniquement, et toute référence qui ne se résout pas. Les règles sont chargées au démarrage du serveur et à la construction de l'environnement d'exécution d'une organisation, et rechargées quand le modèle ou les paramètres changent et quand un secret de l'organisation est enregistré ou supprimé.

La liste s'applique à chaque sortie qu'écrit Provisa :

- chaque span, sous forme d'une copie expurgée remise à chaque exportateur, et la vue des spans récents ;
- chaque enregistrement de journal du pipeline de journaux OpenTelemetry de Provisa, et chaque ligne qu'écrit un gestionnaire de journalisation, sortie standard et journaux des conteneurs compris ;
- le texte de requête du journal d'audit, avant d'être haché et chiffré, de sorte que ni le texte ni son hachage ne révèlent une valeur reconnue ; et le détail de la piste administrative ;
- les messages d'erreur qu'un client reçoit par HTTP, pgwire, gRPC, Arrow Flight, MCP et Bolt. Une erreur dans une réponse réussie, comme une liste `errors` GraphQL dans une réponse 200 ou la dernière trame d'un abonnement, est expurgée de la même façon qu'une erreur dans une réponse 400 ;
- le texte que Provisa envoie à un modèle, comme un prompt ou une entrée d'embedding, qui porte le marqueur nu.

Les règles de votre organisation ne s'appliquent qu'au texte que votre organisation a produit : ses spans, enregistrements de journal, entrées d'audit et piste administrative, et ce que ses requêtes envoient aux clients et aux modèles. Certains enregistrements ne viennent d'aucune organisation, comme une ligne écrite au démarrage. Ceux-là reçoivent les motifs intégrés, les règles du déploiement et chaque valeur secrète que Provisa détient, de sorte qu'aucun secret n'est écrit faute d'organisation. Les secrets d'une autre organisation ne sont jamais reconnus dans le texte de votre organisation, y compris pendant que vos propres règles sont encore en cours de chargement. Deux erreurs passent sans expurgation : un corps d'erreur HTTP de plus de 1 Mio, et l'erreur d'un flux Arrow Flight qui échoue après avoir commencé à envoyer.

Une source fédérée tient ses propres logs, que Provisa n'écrit pas et ne peut pas atteindre. Les traces qu'une source garde des instructions que Provisa lui envoie relèvent de la protection de cette source.

## Statistiques par MCP {: #statistics-over-mcp }

Les outils statistiques MCP (`describe`, `correlate`, `regress`, `compare`, `forecast`) exécutent le SQL défini par un client MCP dans le pipeline gouverné sous le rôle du client, donc les règles de lignes, le masquage et l'expurgation s'appliquent à ce qu'ils analysent. Les outils statistiques ne renvoient que des résultats, donc les lignes derrière une analyse n'entrent jamais dans le contexte du modèle. C'est la minimisation des données par défaut.

Le contrôle d'accès est ce qui limite ce que l'IA peut apprendre. Pour garder les identités hors de sa portée, ne nommez le rôle sous lequel elle agit que dans les restrictions des colonnes qui n'identifient personne ; un rôle qui peut lire une colonne peut l'agréger, et des agrégats sur de petits groupes peuvent encore identifier des individus.

## Couverture des colonnes sensibles {: #sensitive-column-coverage }

La vue `sensitive_coverage` du domaine meta liste chaque colonne sensible de l'organisation avec la valeur fictive et la règle synthétique qu'elle déclare et un statut : `covered`, `no_fake`, ou `inadequate` quand l'une des vérifications d'adéquation de Provisa a échoué. Les vérifications cherchent une valeur fictive qui laisse les valeurs réelles inchangées, une valeur fictive dont le type ne correspond pas à ce que contient la colonne, et une valeur fictive ou une règle qui lit la valeur réelle d'une autre colonne sensible. Un data steward voit les colonnes sans valeur fictive dans le détail de chaque environnement, et un environnement Test (fake) refuse de servir des données tant que chaque colonne sensible n'en a pas une. Les vérifications et la vue sont décrites dans [Construire des environnements de test](test-data.md#coverage-and-adequacy-checks).

## Jugements en revue {: #judgments-under-review }

Les choix de gouvernance reposent sur le jugement, et un jugement peut être faux ou devenir obsolète quand les faits sur lesquels il reposait changent. Chaque jugement de gouvernance peut porter un **pourquoi** : un tag sur un objet, la valeur fictive et la règle synthétique d'une colonne, une entrée de masque, une règle de lignes et une restriction d'écriture. Un pourquoi contient la raison retenue, le but, les bases nommées citées et une date de revue, le tout facultatif. Sur une attribution de tag, la raison est son propre `reason` ; sur une règle de lignes, le but est sa description obligatoire. Provisa enregistre qui a pris la décision, quand, et sur quelle preuve de profil : la dernière exécution de profil de la table et un résumé de celle-ci. Il les enregistre à chaque sauvegarde qui modifie la décision ou son pourquoi. Une sauvegarde qui omet le pourquoi conserve celui qui est stocké, et un fichier de modèle porte chaque pourquoi dans un bloc `why:`.

Les **bases nommées** sont le contexte que les données ne peuvent pas montrer : une réglementation, une politique, une stratégie. Un jugement les cite par id dans une courte liste (`/admin/judgments/bases`). Un détenteur de `access_config` déclare une base modifiée avec une note, et chaque jugement qui la cite et a été décidé avant devient aussitôt obsolète.

La revue s'exécute toutes les heures pour chaque organisation, à la fin de chaque exécution de profil pour la table profilée, et aussitôt qu'une base est déclarée modifiée. Elle place ce qu'elle trouve dans une seule file :

| Catégorie | Constaté quand |
|---|---|
| Faux | une vérification d'adéquation de la valeur fictive d'une colonne sensible échoue, ou la règle synthétique d'une colonne sensible copie des valeurs réelles |
| Obsolète par les données | le profil a dérivé sur la colonne décidée (selon les seuils propres au profileur), son type plausible, sa famille ou son type de données a changé, une colonne a été ajoutée à la table, la colonne décidée a été supprimée ou retypée, ou l'auteur de la décision n'est plus membre |
| Obsolète par le contexte | une base citée a été déclarée modifiée après la décision, la date de revue est arrivée, ou le `expires_on` d'une attribution de tag est passé |
| Non décidé | une colonne sensible n'a pas de valeur fictive, ou une colonne a été ajoutée à une table qui porte un tag sensible ou une valeur fictive |
| À examiner | un identifiant de source est stocké comme valeur et non comme référence ; la source d'un environnement de test lit la connexion de prod ; aucune authentification n'est configurée ; l'administrateur d'amorçage n'est pas réclamé ; un listener sert sans TLS ; un rôle ou une source atteint tous les domaines ; une attribution de tag expirée est toujours en vigueur |

La dernière catégorie est seulement observée. Rien dans la revue ne refuse quoi que ce soit. `GET /admin/judgments/findings` liste les constats ouverts qu'un appelant peut voir ; un constat sur une colonne sensible exige `sensitive_data`, tout autre `view_governance`. *Réaffirmer* (`POST /admin/judgments/findings/{id}/reaffirm`) enregistre de nouveau le jugement avec la preuve du jour et exige le droit qui modifie la décision. Un constat de posture est écarté avec une note (`.../dismiss`, `access_config`). Un constat que la revue ne voit plus est levé. Comme preuve d'audit, la vue `judgment_review` du domaine ops relie chaque constat au pourquoi de son jugement et s'interroge sous l'accès par rôle et par domaine.

## Limitation de débit {: #rate-limiting }

Les limites par rôle se règlent dans `provisa.yaml` : requêtes par seconde, abonnements SSE simultanés et flux Arrow Flight simultanés. Elles sont vérifiées à l'API, avant toute compilation ou exécution, et une requête au-delà de la limite reçoit HTTP 429 avec un en-tête `Retry-After`.

Les requêtes en langage naturel (`POST /query/nl`) ont leur propre limite, `nl.rate_limit`, en requêtes par minute et par rôle. Une requête au-delà est refusée avant tout appel au LLM.

Les compteurs vivent dans Redis (`cache.redis_url`) sous forme de fenêtres glissantes, sans rien de propre à une instance : une limite tient quel que soit le nombre d'instances Provisa que vous faites tourner.

## Limite de complexité des requêtes {: #query-complexity-limit }

Une limite de débit plafonne le nombre de requêtes qu'envoie un rôle. La limite de complexité plafonne ce qu'une instruction peut demander.

Chaque instruction a un score de complexité : les relations qu'elle lit, ses jointures, les colonnes qu'elle sélectionne (un `*` compte pour les colonnes qu'il représente) et les requêtes imbriquées en elle. Une relation lue depuis une source d'API distante (OpenAPI, GraphQL distant, gRPC distant) compte pour 10, car chaque lecture consomme un budget que le système distant fixe pour tous les utilisateurs de cette source.

La limite est `max_query_complexity` dans le `rate_limit` d'un rôle. Le réglage à l'échelle de l'organisation `limits.max_query_complexity` est un plafond pour chaque rôle. Un rôle peut fixer une limite plus basse, et une limite plus haute n'a aucun effet. Aucun des deux n'est défini par défaut.

```yaml
roles:
  - id: analyst
    rate_limit:
      max_query_complexity: 200
```

Le score est mesuré après l'analyse d'une requête et avant sa gouvernance ou son exécution, de sorte qu'une même limite tient sur chaque interface par laquelle une instruction peut arriver : GraphQL, SQL sur HTTP, pgwire, Arrow Flight, gRPC, Cypher, JSON:API et MCP. Une instruction au-delà de la limite est refusée avec son score, la limite et ce qu'elle demandait. Les interfaces HTTP répondent 413. Le refus est consigné comme un refus de politique.

## Authentification {: #authentication }

Fournisseurs d'authentification enfichables :

| Fournisseur | Identifiant | Cas d'usage |
| ---------- | ----------- | ---------- |
| `none` | En-tête X-Provisa-Role | Développement uniquement |
| `basic` | Comptes locaux (bcrypt) + JWT de session | Déploiements autonomes |
| `firebase` | Jeton d'ID Firebase | Production |
| `keycloak` | JWT Keycloak | Entreprise |
| `oauth` / `oidc` | JWT OIDC | PingFed, Okta, Azure AD, Auth0 |
| `ldap` | Nom d'utilisateur et mot de passe de l'annuaire (LDAP ou Active Directory) | Annuaires d'entreprise |
| `saml` | Assertion signée SAML 2.0, puis un JWT de session | Authentification unique d'entreprise |
| `simple` | bcrypt + JWT | Tests |

`ldap` connecte un utilisateur par recherche puis liaison : Provisa se lie en tant que compte de service, trouve l'unique entrée que désigne le nom d'utilisateur, puis se lie en tant que cette entrée avec le mot de passe présenté, de sorte que l'annuaire le vérifie. Les groupes de l'utilisateur deviennent ses rôles. Le compte et ses groupes sont relus à chaque retour d'un jeton de session, de sorte qu'un utilisateur retiré de l'annuaire, ou d'un groupe, perd cet accès avant l'expiration du jeton. `ldaps://` et StartTLS sont tous deux pris en charge.

`saml` est du SSO Web Browser initié par le SP. La signature XML de la réponse est vérifiée par rapport aux métadonnées du fournisseur d'identité, et les claims ne sont lus que dans l'élément signé. L'émetteur (Issuer), l'audience (Audience), l'URL ACS, l'expiration et `InResponseTo` sont tous vérifiés. Les réponses non sollicitées (initiées par l'IdP), les assertions chiffrées, les documents avec DOCTYPE, les assertions multiples et les signatures SHA-1 sont refusés. Une session SAML n'est pas revérifiée auprès du fournisseur d'identité : un utilisateur retiré de ce côté conserve l'accès jusqu'à l'expiration du jeton de session.

Correspondance des rôles : claims d'identité → rôle Provisa via des règles configurables. Le champ `assignments_source` contrôle d'où viennent les attributions de rôles : `claims` les lit dans les claims du jeton JWT (par défaut), `provisa` les lit dans le magasin d'attributions interne de Provisa. Un déploiement multi-tenant (`multitenancy: true`) accorde lui-même les rôles, par organisation, et doit donc utiliser `assignments_source: provisa` : avec `claims`, il ne démarre pas, et un changement de réglages qui produirait cette combinaison est refusé. Un déploiement mono-tenant peut utiliser l'un ou l'autre.

Un superutilisateur configuré dans `provisa.yaml` (nom d'utilisateur plus un mot de passe issu d'un secret d'environnement) reçoit toujours le rôle admin et toutes les capacités, quel que soit le fournisseur configuré, un chemin d'amorçage pour la configuration initiale.

### Quand une modification prend effet {: #when-a-change-takes-hold }

Retirer une attribution de rôle, une adhésion, un compte ou un jeton d'accès personnel s'applique à toute nouvelle requête dans les 5 secondes suivant l'enregistrement. Il en va de même pour une modification qui donne un accès. C'est pareil sur chaque surface, chaque worker et chaque instance, et aucun paramètre ne le change.

- **Les requêtes déjà en cours** se terminent avec les droits avec lesquels elles ont commencé.
- **Les connexions pgwire et Bolt ouvertes** sont vérifiées avant chaque instruction. Une connexion dont les rôles ont changé continue avec ceux que son utilisateur détient maintenant, et garde ses instructions préparées. Un résultat ou un curseur qu'elle lisait encore se termine par une erreur qui le dit ; exécutez à nouveau l'instruction. Une connexion dont le compte, le jeton, l'adhésion ou le rôle nommé n'existe plus est fermée avec « not permitted ».
- **Un résultat récupéré par morceaux** est revérifié quand une requête ultérieure demande d'autres lignes (un `Execute` pgwire après un `Sync`, un `FETCH` depuis un curseur).
- **Les abonnements et les sinks Kafka en cours** vérifient l'accès de leur propriétaire toutes les 30 secondes.
- **Un worker qui ne peut pas joindre le plan de contrôle** pendant 5 secondes refuse les requêtes jusqu'à ce qu'il le puisse. Une connexion ouverte est invitée à réessayer et reste ouverte. Elle reçoit le même message tant que son worker charge un rôle créé quelques instants plus tôt.
- **Une attribution ou un jeton avec une expiration** prend fin à cet instant. Une connexion pgwire ou Bolt ouverte qui s'est connectée avec un jeton (un jeton d'accès personnel, un jeton de session Provisa ou celui d'un fournisseur d'identité) est fermée à sa prochaine instruction après l'expiration du jeton, et l'erreur dit qu'il a expiré. Un mot de passe n'expire pas.

La définition propre d'un rôle et ses filtres de lignes font partie du modèle. Une modification de ceux-ci s'applique quand chaque worker charge le modèle, dans l'[intervalle de rechargement des paramètres](environments.md#changing-the-model-of-a-running-server).

Les comptes d'un fournisseur d'identité externe appartiennent à ce fournisseur. En désactiver un chez lui bloque la connexion suivante. Ce qu'il advient d'une connexion pgwire ou Bolt déjà ouverte dépend de la possibilité pour Provisa d'interroger à nouveau le fournisseur :

- **Les comptes LDAP et Firebase, et les groupes issus de `auth.directory`,** sont relus par la première instruction dès que 5 secondes se sont écoulées depuis la dernière lecture. La connexion détient alors ce qu'une nouvelle connexion de l'utilisateur recevrait : ses rôles, ses listes de droits et ses attributs. Si le compte a été supprimé ou désactivé, la connexion est fermée. Pour LDAP, Provisa lit dans l'entrée du compte s'il est désactivé : `userAccountControl` dans Active Directory (`msDS-UserAccountDisabled` dans ses Lightweight Directory Services), `nsAccountLock` dans 389 Directory Server et FreeIPA, `pwdAccountLockedTime` valant `000001010000Z` dans OpenLDAP, et `loginDisabled` dans eDirectory. Le compte de service doit pouvoir lire cet attribut ; dans Active Directory, tant qu'il ne peut pas lire `userAccountControl`, les instructions d'une connexion sont refusées, de même que toute requête d'une session de navigateur (HTTP 503). Un compte qui a expiré, ou qui est verrouillé pour un temps après des mots de passe erronés, est refusé à sa prochaine authentification et garde les connexions qu'il a.
- **Un jeton Firebase portant un claim que le compte n'a pas, ou a avec une autre valeur,** ferme la connexion, et l'erreur dit de se connecter à nouveau. Cela vaut pour les claims personnalisés et pour le profil : nom, adresse e-mail et si elle est vérifiée, photo et numéro de téléphone. Modifier un claim du compte, ou changer son nom ou son adresse, oblige donc à se connecter à nouveau. Placez les rôles, les listes et les attributs dans les [claims personnalisés du compte](sources.md#authentication).
- **Les autres connexions OIDC, OAuth et SAML** ne peuvent pas être revérifiées auprès du fournisseur. Une connexion ou un jeton de session fonctionne jusqu'à l'expiration de son jeton. Pour arrêter l'un ou l'autre plus tôt, retirez dans Provisa l'adhésion ou les attributions de l'utilisateur.

### Surfaces et identifiants {: #surfaces-and-credentials }

Chaque surface authentifie les appelants par le même fournisseur : un identifiant qui fonctionne sur l'une fonctionne sur toutes, partout où le protocole peut le transporter.

| Surface | Mot de passe | Jeton du fournisseur | Jeton d'accès personnel | Certificat client (mTLS) |
| --------- | ---------- | ---------------- | ----------------------- | --------------------------- |
| HTTP (REST, JSON:API, GraphQL) | `Authorization: Basic` | `Authorization: Bearer` | `Authorization: Bearer` | via un proxy de terminaison |
| pgwire | champ de mot de passe (en clair ou SCRAM) | champ de mot de passe, déploiements OIDC | champ de mot de passe | oui |
| Bolt | schéma `basic` | schéma `bearer` | schéma `bearer` | oui |
| Arrow Flight | — | `token` dans la charge utile du ticket ; en-tête d'appel `authorization: Bearer` sur `list_flights`, `get_flight_info`, `get_schema` et chaque appel Flight SQL ; la poignée de main n'accepte aucun identifiant | idem | oui |
| gRPC | — | métadonnées `authorization` | métadonnées `authorization` | oui |
| Airport (extension DuckDB `airport`, sur option) | — | `authorization: Bearer` (l'`auth_token` du secret) | idem | — |
| MCP | — | `Authorization: Bearer` | `Authorization: Bearer` | via un proxy de terminaison |

L'extension DuckDB `airport` ne peut envoyer que l'`auth_token` bearer de son secret. Un client DuckDB y place un jeton du fournisseur ou un jeton d'accès personnel et agit sous le rôle auquel son identité se résout. Tout client capable de définir des en-têtes d'appel peut demander l'un de ses rôles, ou un ensemble séparé par des virgules, dans `x-provisa-role`.

Chaque surface vous dit quel genre de refus vous avez reçu. Un identifiant absent, rejeté ou inutilisable donne un refus d'authentification : HTTP 401, gRPC `UNAUTHENTICATED`, Arrow Flight et Airport `Unauthenticated`. Un identifiant valide qui demande à agir sous un rôle que son identité ne détient pas donne un refus d'autorisation, qui nomme le rôle : HTTP 403, gRPC `PERMISSION_DENIED`, Arrow Flight et Airport `Unauthorized`. Une exception vient de la bibliothèque cliente Arrow, pas du serveur. Quand `get_schema` de Flight est refusé, un client Python voit une erreur Arrow générique qui porte la raison du serveur mais pas le genre ; `list_flights`, `get_flight_info` et `do_get` transmettent bien le genre.

Un `—` dans le tableau signifie que le protocole n'a pas de champ de nom d'utilisateur auquel associer un mot de passe ; les formes à jeton le couvrent. pgwire est le cas inverse. Son paquet de démarrage n'a qu'un champ secret et aucun schéma, donc c'est le secret lui-même qui choisit la méthode : un jeton d'accès personnel est reconnu à son préfixe, le secret est lu comme un jeton bearer quand le fournisseur configuré émet des jetons, et tout le reste est un mot de passe. Ce choix se fait une fois, et un identifiant que le validateur choisi refuse n'est pas retenté auprès d'un autre.

### Jetons d'accès personnels {: #personal-access-tokens }

Un jeton d'accès personnel est un secret bearer de longue durée que vous créez pour un client incapable de se connecter de façon interactive : un script, un outil de BI, un pilote. Il porte sa propre organisation et ses portées, les rôles sous lesquels il peut agir, et chaque surface le vérifie avec le même validateur, si bien qu'aucune n'a besoin de savoir ce que c'est.

Sur le réseau, il s'écrit `provisa_pat_` suivi de 43 caractères base64 sûrs pour les URL. Le préfixe envoie un secret présenté vers le magasin de jetons plutôt que vers le fournisseur d'identité, et rend un jeton divulgué facile à retrouver dans les journaux et les dépôts.

Seul le SHA-256 du secret est conservé. Vous voyez le secret une fois, à sa création, et il ne peut plus être récupéré ensuite ; la liste de vos jetons montre un préfixe d'affichage et des dates, jamais un identifiant utilisable. Vous créez, listez et révoquez vos propres jetons avec `POST /auth/tokens`, `GET /auth/tokens` et `DELETE /auth/tokens/{token_hash}`, ou dans la section des jetons de votre profil dans l'interface d'administration.

Un jeton valide se résout vers le compte de son propriétaire, avec identifiant, e-mail et nom affiché : une ligne d'audit ou un rapport d'utilisation écrit sous un jeton nomme la personne et non l'identifiant. Lequel de ses jetons a agi est consigné à part, dans `raw_claims["token_name"]`. Un jeton peut porter une expiration, après laquelle il est refusé, et retirer l'appartenance d'un utilisateur révoque ses jetons avec elle.

Avec un fournisseur d'identité externe, un jeton suit aussi l'authentification de son propriétaire. Avec LDAP et Firebase, Provisa relit le compte lorsque le jeton est utilisé. Avec Firebase, si les listes de droits du compte ont gagné une entrée depuis la dernière authentification, le jeton est refusé jusqu'à ce que son propriétaire se connecte à nouveau. OIDC, OAuth, Keycloak et SAML ne peuvent pas être interrogés : le jeton utilise donc les rôles et les listes de droits de la dernière authentification de son propriétaire. Une fois celle-ci expirée, le jeton est refusé jusqu'à ce que le propriétaire se connecte à nouveau, ce qui peut arrêter un script sans surveillance. Pour l'éviter, faites détenir les rôles par Provisa (`assignments_source: provisa`), n'incluez pas de listes de droits dans l'authentification et vérifiez que le jeton du fournisseur porte son heure d'émission (`iat`). Le jeton fonctionne alors jusqu'à son expiration ou sa révocation, ou jusqu'à ce que son propriétaire perde le rôle.

**Mise à niveau depuis 0.1.0-alpha.521 ou une version antérieure.** Ces versions n'enregistraient pas les authentifications. Après la mise à niveau, un jeton dont le propriétaire a son compte chez un fournisseur d'identité externe est refusé jusqu'à ce que ce propriétaire se connecte une fois. Demandez aux propriétaires de jetons de se connecter avant la prochaine exécution de leurs scripts.

### SCRAM-SHA-256 sur pgwire {: #scram-sha-256-on-pgwire }

Avec le fournisseur `basic`, définir `auth.scram: true` fait annoncer à pgwire SASL (code d'authentification 10) avec le mécanisme `SCRAM-SHA-256`, de sorte qu'un mot de passe est prouvé plutôt qu'envoyé. Le channel binding (`SCRAM-SHA-256-PLUS`) n'est pas proposé.

SCRAM a besoin d'un vérificateur RFC 5802, qui ne peut pas être dérivé d'un hachage bcrypt. Un vérificateur est écrit chaque fois qu'un mot de passe passe en clair (inscription, connexion, changement de mot de passe, réinitialisation par un administrateur) de sorte qu'un déploiement qui active SCRAM collecte des vérificateurs à mesure que ses utilisateurs s'authentifient, et la première connexion SCRAM de chaque utilisateur suit sa prochaine saisie de mot de passe. Un utilisateur sans vérificateur reçoit un échange factice impossible à distinguer d'un vrai, afin que le réseau ne révèle pas qui a migré.

### TLS mutuel {: #mutual-tls }

La vérification du certificat client déplace le premier contrôle dans la poignée de main TLS, si bien qu'un appelant sans certificat signé par la CA du déploiement n'atteint jamais la couche des identifiants. Elle est disponible sur pgwire, Bolt, gRPC et Arrow Flight, les quatre transports qui terminent leur propre TLS.

| Variable | Signification |
| ---------- | --------- |
| `PROVISA_MTLS_CLIENT_CA` | Paquet PEM des CA autorisées à signer les certificats clients |
| `PROVISA_MTLS_MODE` | `required` (par défaut dès qu'une CA est définie) ou `optional` |
| `PROVISA_MTLS_BIND_PRINCIPAL` | Si vrai, le nom commun du certificat doit égaler le nom d'utilisateur sous lequel la connexion s'authentifie ensuite |

Les surcharges par protocole suivent le même nommage que les réglages TLS. Rien n'est déduit : un mode défini sans CA refuse de démarrer, et un mode non reconnu refuse de démarrer plutôt que d'être lu comme le voisin le plus sûr. Un déploiement qui croit exiger des certificats clients et ne le fait pas est en plus mauvaise posture qu'un déploiement qui ne démarre pas.

### Versions de TLS {: #tls-versions }

Chaque écouteur que Provisa termine (l'API HTTP et l'UI, pgwire, Bolt, MCP, gRPC et Arrow Flight) accepte TLS 1.2 et TLS 1.3, et refuse TLS 1.0 et 1.1. Provisa ne fixe elle-même ni version de protocole ni liste de chiffrements. Les écouteurs pgwire et Bolt utilisent les valeurs par défaut serveur de `ssl` de Python (minimum TLS 1.2). gRPC et Arrow Flight utilisent les valeurs par défaut de gRPC (minimum TLS 1.2). Les versions ne sont pas configurables.

**Clients TLS 1.2 de l'écouteur HTTP.** L'API HTTP et l'UI sont servies par un écouteur compilé. Il accepte un client TLS 1.2 qui propose une suite ECDHE avec AES-GCM ou ChaCha20-Poly1305, et refuse celui qui ne propose que des suites de chiffrement DHE ou CBC. Les clients TLS 1.3 ne sont pas concernés, ni les autres écouteurs. Sous Windows, l'écouteur HTTP utilise lui aussi les valeurs par défaut de `ssl` de Python.

### Limitation des connexions {: #login-throttling }

Deviner des mots de passe ne dépend pas du protocole, car le même compte peut être attaqué via HTTP, pgwire et Bolt. Le compteur vit donc dans la couche de validation des identifiants, de sorte qu'un verrouillage obtenu n'importe où s'applique partout.

Elle est active par défaut (cinq échecs en cinq minutes verrouillent le sujet pendant quinze minutes) et se règle sous `auth.login_throttle`. Un sujet verrouillé est refusé avant même que l'identifiant soit examiné, et une authentification réussie efface l'historique de ce sujet.

La clé est le principal que porte le protocole. Une surface uniquement bearer ne porte pas de principal, la clé est donc un condensé de l'identifiant lui-même ; ce que cela empêche, c'est qu'un mauvais jeton soit rejoué sans limite. Le magasin est par processus, donc un déploiement qui exécute plusieurs workers d'API autorise jusqu'à `max_attempts` par worker. La limitation freine la devinette, ce n'est pas un quota distribué.

### Sondage de rôles {: #role-probing }

Nommer un rôle que l'appelant ne détient pas est traité comme un événement de sécurité détecté de gravité élevée, sur chaque surface : l'API HTTP, MCP, pgwire, Bolt, Arrow Flight, le service Flight airport et gRPC. Un client légitime nomme les rôles qui lui ont été donnés ; celui qui en nomme un autre est soit défaillant, soit en train de sonder.

La requête est refusée. L'appelant n'apprend que « not permitted », rien sur l'existence du rôle, et la connexion ou la session se termine là où il y en a une : la connexion pgwire, la session Bolt, l'appel gRPC, la session MCP. L'exception est l'API HTTP avec tout identifiant autre qu'un jeton d'accès personnel, car le navigateur y présente sa session ou le jeton de son fournisseur d'identité, si bien que le refus continue de nommer le rôle.

Le reste dépend de l'identifiant et du transport :

| Identifiant | Transport | Suspendu |
|---|---|---|
| Le jeton d'un visiteur d'un bac à sable de démo | l'API HTTP | rien |
| Jeton d'accès personnel | tout | le jeton |
| Jeton signé par un fournisseur d'identité externe | MCP, pgwire, Bolt, Flight, gRPC | l'accès par jeton du principal à l'organisation |
| Jeton signé par un fournisseur d'identité externe | l'API HTTP | rien |
| Une session ou un mot de passe que ce déploiement vérifie | tout | rien |
| Une session MCP locale (sans bearer) | MCP | rien ; l'événement va au journal de l'opérateur |

L'API HTTP fait exception parce que le navigateur présente le même jeton bearer qu'un client d'API, si bien que le serveur ne peut pas les distinguer, et qu'un onglet qui nomme encore un rôle que l'utilisateur a perdu depuis (après qu'un administrateur a modifié ses rôles, ou un changement d'organisation) est courant. MCP et les autres transports ne sont jamais une session de navigateur. L'événement y est refusé, enregistré et notifié comme tout autre ; seule la suspension est omise. Le jeton d'un visiteur d'un bac à sable de démo est un jeton d'accès personnel, mais c'est le seul identifiant de l'onglet du navigateur du visiteur ; sur l'API HTTP il est donc traité comme une session : refusé et consigné, jamais suspendu.

Un jeton suspendu est refusé comme un jeton révoqué. Un principal dont l'accès par jeton est suspendu est refusé sur MCP, pgwire, Bolt, Flight et gRPC dans cette organisation, et peut toujours se connecter à l'interface. Seul un administrateur lève une suspension ; rien ne la lève au bout d'un délai. Équipe → Accès suspendu liste chaque suspension avec l'événement qui l'a causée et la lève (`GET /admin/orgs/{org}/suspensions`, `POST /admin/orgs/{org}/suspensions/lift`).

Chaque événement est écrit dans le journal d'administration de l'organisation (action `security.role_probe`) avec le principal, l'identifiant de l'identifiant, l'adresse du client, le transport, le point de terminaison ou l'outil, le rôle nommé, les rôles détenus, l'heure et les identifiants des instructions auditées les plus récentes du principal. Leur texte reste dans le journal d'audit des requêtes et se lit avec le droit `view_governance`.

Les administrateurs de l'organisation reçoivent un e-mail là où le déploiement envoie du courrier. L'événement est aussi envoyé en JSON au webhook de sécurité de l'opérateur lorsque `security.webhook_url` est défini. Ce qui quitte l'organisation nomme le principal, l'identifiant de l'identifiant, le transport, le point de terminaison, le rôle nommé, l'heure et la gravité, avec un lien vers la vue d'administration ; il ne contient aucune instruction ni aucun rôle détenu. Un avis qui ne peut être livré est journalisé et n'annule jamais le refus ni la suspension.

### Nommer l'organisation {: #naming-the-org }

En mode multi-tenant, chaque requête nomme l'organisation à laquelle elle est destinée. Appartenir à exactement une organisation ne la nomme pas : une requête qui n'en nomme aucune est refusée, et le refus indique quoi envoyer. Chaque surface nomme une organisation ainsi :

| Surface | Comment un client nomme l'organisation |
| ------- | -------------------------- |
| HTTP (interface, REST, GraphQL) | Le nom d'hôte propre de l'organisation, `acme.provisa.dev`, ou l'en-tête `X-Org-Provisa` sur l'hôte du plan de contrôle |
| pgwire | Le nom de la base de données (`psql -d acme`, le champ de base de données d'un outil BI), ou le nom d'hôte propre de l'organisation composé en TLS |
| Bolt | Le nom de la base de données, `<org>.provisa_<role>` (ou `<org>.provisa_ops_<role>`), ou le nom d'hôte propre de l'organisation composé en TLS |
| Arrow Flight | `"org"` dans le ticket |
| gRPC | L'en-tête de métadonnées `x-provisa-org` |
| MCP (transport HTTP) | Le nom d'hôte propre de l'organisation, ou l'en-tête `X-Org-Provisa` |
| Client Python | `org=` sur `ProvisaClient`, `connect()` et `adbc_connect()` ; `?org=` dans une URL SQLAlchemy |

Un client pgwire qui compose un nom d'hôte en TLS l'envoie dans le ClientHello TLS, et Provisa y lit l'organisation. Lorsque le nom d'hôte et le nom de la base de données nomment tous deux une organisation et diffèrent, la connexion est refusée ; aucun n'est préféré. Le nom de base de données `provisa`, la valeur par défaut, ne nomme aucune organisation, et un outil BI connecté à une organisation affiche
cette organisation comme sa base de données. Sur Bolt, `SHOW DATABASES` liste un `<org>.provisa_<role>` par organisation à laquelle
l'utilisateur appartient ; un simple `provisa_<role>` est refusé en mode multi-tenant, et une session reste dans
l'organisation qu'elle a nommée en premier.

Un nom est une demande, pas une autorisation. Il atteint partout le même résolveur, qui refuse une organisation dont le principal authentifié n'est ni membre ni détenteur du droit inter-organisations.

Un jeton d'accès personnel est émis pour une organisation et la nomme lui-même. Il n'ouvre que cette organisation : une requête qui en nomme une autre est refusée, même lorsque le propriétaire du jeton appartient aux deux.

Un déploiement mono-tenant n'a pas d'organisation à nommer. Aucune surface n'y lit un nom d'hôte, un nom de base de données ou un en-tête à cet effet.

## Secrets entre organisations {: #secrets-across-organizations }

Les secrets d'une organisation ne sont lus que par cette organisation. Dans le magasin propre de Provisa, chaque secret est conservé sous son organisation. Dans un service central (Vault, AWS Secrets Manager, GCP Secret Manager, Azure Key Vault) d'un déploiement de nombreuses organisations, chaque lecture se fait à l'intérieur du préfixe de l'organisation qui lit, et une référence qui en sortirait est refusée. Les préfixes et les étapes pour déplacer les secrets existants sous eux se trouvent dans [Secrets](secrets.md#one-organizations-secrets-in-a-central-service).

## Télémétrie entre organisations {: #telemetry-across-organizations }

Sur un déploiement partagé par de nombreuses organisations, les signaux opérationnels (`"ops"."traces"` et, sur le moteur Trino, les métriques et journaux à côté) forment un seul magasin où arrive le travail de chaque organisation. Chaque span enregistre l'organisation pour laquelle il a été démarré, conservée comme `tenant_id`, et chaque lecture des signaux ne renvoie que les lignes de l'organisation qui lit, quel que soit le rôle. Un span démarré hors du travail de toute organisation (le démarrage du serveur, par exemple) n'appartient à aucune et n'est lu par aucune. L'administrateur de la plateforme n'a accès aux données d'aucune organisation et n'en lit aucune via Provisa.

Les signaux opérationnels sont conservés indéfiniment sur les deux moteurs, comme le journal d'audit : la compaction réécrit les fichiers où ils sont stockés et n'en supprime aucune ligne. Sur Trino, ce sont les tables Iceberg du catalogue `otel`. Sur un moteur natif (DuckDB), le serveur dépose ses propres enregistrements de traces en fichiers Parquet dans son dossier de télémétrie et le moteur les lit sous le même nom, `"ops"."traces"`, avec la vue de lignage des rafraîchissements `"ops"."mv_refresh_lineage"` par-dessus ; les deux sont lus selon la même règle par organisation.

Les signaux sont conservés en clair dans leur magasin. Une charge de travail qui exige plus qu'une frontière par organisation au sein d'un déploiement tourne sur un déploiement dédié ; une charge très sensible ou réglementée est auto-hébergée.

## Travail en arrière-plan entre organisations {: #background-work-across-organizations }

Un processus qui sert de nombreuses organisations exécute le travail en arrière-plan de chacune en tant que cette organisation. Le traitement des changements de chaque organisation (la boucle d'événements qui dépose les changements des sources et rafraîchit les vues qui les lisent), ses constructions de réplicas et les déclencheurs de table qu'ils lancent appartiennent à son propre runtime : un changement est traité par la tâche de sa propre organisation, lit sa source avec l'adresse et l'identifiant de cette organisation, et écrit dans le magasin de cette organisation. Chaque environnement d'une organisation détient son propre slot de réplication logique PostgreSQL et sa publication, nommés d'après l'organisation, l'environnement et la source, de sorte que deux organisations qui nomment une source de la même façon sur une même base lisent chacune leurs propres changements.

## Résidence des données {: #data-residency }

Sur un déploiement à régions, une table peut nommer une région comme son domicile, et ses données personnelles y sont stockées et traitées.

- Seule la région domicile construit et rafraîchit le réplica de la table. Toute autre région lit ce réplica sur place, avec les règles de ligne et de colonne du lecteur appliquées dans la région domicile, de sorte que n'en sort que ce que le lecteur peut voir.
- Une région domicile dont le réplica n'est pas construit, ou dont les magasins sont injoignables, refuse la lecture (`query.home_region_unavailable`). La source n'est jamais lue en direct depuis une autre région à la place.
- Un brouillon n'est prévisualisé que là où il vit. Une table en brouillon qui nomme une région n'est lue pour l'aperçu de son responsable que sur les nœuds de cette région et refusée ailleurs ; la copie que dépose l'aperçu y est conservée pour sa publication. Une copie qu'une région quelconque détient d'une table, brouillon ou publiée, dont le domicile est désormais une autre région est retirée puis supprimée.
- Définir, changer ou retirer la région d'une table exige le droit `data_residency` pour les régions concernées, en plus de posséder la table par son domaine. Un déménagement peut passer par le brouillon, de sorte que la table n'est servie nulle part entre les deux.

Les règles de ligne et de colonne écrites sur la région du nœud qui répond (`current_setting('provisa.region')`) et sur l'attribut `region` des membres décident de ce qui passe d'une région à l'autre. [Régions](regions.md) décrit en détail les régions, l'attribution de domicile et ces règles.

## Durcissement du déploiement {: #deployment-hardening }

### Identifiants des magasins et où ils écoutent {: #store-credentials-and-where-the-stores-listen }

Les magasins fournis n'ont aucun identifiant par défaut. Le magasin de modèle PostgreSQL, Redis, MinIO, le compte administrateur de Grafana et le secret partagé du cluster Trino reçoivent chacun une valeur générée pour le déploiement :

- Les lanceurs (`provisa start`, les installeurs de bureau et de serveur) les génèrent une fois et les conservent dans `~/.provisa/store-credentials.env` (mode 600). Une valeur déjà présente dans l'environnement est utilisée telle quelle, et un nœud secondaire, qui utilise les magasins du primaire, refuse de démarrer sans ceux du primaire.
- Les modules Terraform les génèrent avec `random_password` et donnent les mêmes valeurs à chaque nœud. Ils sont conservés dans l'état Terraform, protégez donc l'état comme vous protégeriez les mots de passe.
- Le chart Helm n'en définit aucun. Il exige un Secret que vous créez, désigné par `credentials.existingSecret`, contenant `pg-password`, `source-pg-password` (le mot de passe de `provisa_source`, le compte avec lequel se connectent les sources PostgreSQL du chart), `redis-password`, `minio-access-key`, `minio-secret-key`, `grafana-admin-password` et `trino-shared-secret`.

Redis exige son mot de passe, et le mot de passe du rôle PostgreSQL est redéfini à chaque démarrage pour qu'un volume créé auparavant suive le mot de passe actuel du déploiement. Les magasins, le moteur de fédération et les services de télémétrie publient leurs ports sur une seule adresse, `PROVISA_STORE_BIND_IP` : `127.0.0.1` sur un nœud isolé, ou l'adresse privée du primaire lorsque des secondaires s'y connectent. Le compte administrateur de Grafana reçoit le mot de passe généré ; la pile compose laisse des visiteurs anonymes consulter les tableaux de bord, et le chart Helm n'admet aucun visiteur anonyme.

### Chiffrement du transport {: #transport-encryption }

Chaque listener que Provisa termine sert du TLS (voir [Versions de TLS](#tls-versions)). Un nœud serveur utilise le certificat de `PROVISA_TLS_CERT`/`PROVISA_TLS_KEY`, ou en génère un auto-signé. Le chart Helm sert du TLS par défaut (`tls.enabled: true`) à partir du Secret `kubernetes.io/tls` que désigne `tls.secretName`.

### Le PostgreSQL embarqué {: #the-embedded-postgresql }

Les niveaux bureau et natif exécutent PostgreSQL en mode embarqué. Sous macOS et Linux, il écoute sur un socket unix dans son répertoire de données (mode 700), que seul le compte propriétaire du répertoire atteint. Par TCP (Windows, où il écoute sur 127.0.0.1), chaque connexion doit fournir un mot de passe généré pour le répertoire de données et conservé dedans (`provisa.password`, mode 600). Il n'est jamais démarré en root.

### Le moteur de fédération (Trino) {: #the-federation-engine-trino }

- **Entre nœuds.** Un coordinateur et ses workers s'authentifient mutuellement avec le secret partagé généré du déploiement (`internal-communication.shared-secret`). Chiffrer leur trafic est une option de l'opérateur, désactivée par défaut. Tant qu'elle est désactivée, ce trafic reste dans le réseau privé ou le cluster du déploiement. Activez-la là où une exigence de conformité ou de zéro confiance demande le chiffrement à l'intérieur du déploiement. Trino documente qu'elle ralentit les requêtes à fort shuffle (jointures distribuées, agrégations, fonctions de fenêtre) de 10 % à plus de 100 %. Sur un déploiement compose, c'est le paramètre `engine.trino_internal_tls` (Paramètres du déploiement → Moteur), avec le réseau du moteur et l'adresse épinglée du coordinateur à côté, et il s'applique au démarrage suivant. Sous le chart Helm, c'est la valeur `trino.internalTls` ; le chart génère l'autorité de certification et le certificat qu'utilisent les nœuds, les conserve d'une mise à niveau à l'autre et adresse chaque nœud par le nom DNS de son pod. Les moteurs de la plateforme hébergée sont des coordinateurs à nœud unique, sans trafic entre nœuds, et la refusent.
- **Données déversées.** L'exécution tolérante aux pannes chiffre les données d'échange qu'elle déverse avec une clé générée pour chaque requête et supprimée à la fin de celle-ci (`fault-tolerant-execution.exchange-encryption-enabled=true`, défini explicitement). Le déversement sur disque hérité n'est pas utilisé.
- **Organisations sur un moteur.** Les catalogues de chaque organisation lui appartiennent, nommés d'après l'organisation, et les instructions de chaque organisation s'exécutent dans son propre groupe de ressources.
- **Les catalogues, et les identifiants qu'ils contiennent, ne vivent que dans la mémoire du moteur.** Provisa crée chaque catalogue Trino à l'exécution, et chacun contient les propriétés de connexion de sa source, mots de passe compris. Chaque moteur que Provisa exécute les garde en mémoire (`catalog.store=memory`) : aucun catalogue n'est écrit sur le disque du moteur, et aucun n'est monté depuis un fichier. Un coordinateur qui redémarre revient sans catalogues ; chaque processus Provisa le remarque à sa requête suivante, et l'observateur du moteur en moins d'une minute, et recrée les catalogues qu'il sert. Une source Kafka avec des identifiants SASL a besoin d'un fichier : le connecteur Kafka de Trino ne lit ses réglages client que dans un fichier, donc Provisa les y écrit, mot de passe compris, dans `kafka-client/<catalog>.properties`. Le fichier n'est lisible que par Trino. Là où Provisa s'exécute en root, comme dans la pile de conteneurs, il appartient à l'utilisateur de Trino (mode 0600 dans un répertoire 0700). Là où Provisa s'exécute sous un autre utilisateur à côté du conteneur de Trino, comme une installation native, il est confié au groupe de Trino (mode 0640 dans un répertoire 0750) : le groupe est `PROVISA_ENGINE_FILES_GID`, 1000 par défaut, l'utilisateur de Provisa doit en être membre, et une écriture par un utilisateur extérieur est refusée nommément. La clé client d'un hôte de code est écrite de la même façon, et ses certificats, publics, sont lisibles par tous (mode 0644). Dans la pile de conteneurs, le répertoire est un volume en mémoire partagé par l'API et le moteur. Sur les moteurs de la plateforme hébergée, c'est le propre Secret Kubernetes du moteur, gardé dans la mémoire du nœud et lisible par le seul groupe de Trino (mode 0440). Dans les deux cas, le fichier n'atteint jamais un disque. Sur les moteurs hébergés, une source Kafka doit nommer un registre de schémas : une source dont seul le modèle déclare les colonnes des topics est refusée nommément à l'enregistrement ou à l'application, car ses descriptions de tables exigeraient un répertoire qu'on ne peut pas donner au moteur en cours d'exécution. Le démarrage de la pile supprime les fichiers de catalogue et de client Kafka que des versions antérieures ont laissés sur le disque.

### Sources sur un déploiement partagé {: #sources-on-a-shared-deployment }

Sur un déploiement qui héberge de nombreuses organisations, les sources d'une organisation ne peuvent atteindre que des adresses publiques : jamais le réseau privé de la plateforme, où se trouvent son magasin de modèle, son cache et son magasin d'objets. La vérification s'applique lorsqu'une source est enregistrée, par l'interface, l'API d'administration ou une application de configuration, puis de nouveau à chaque connexion et à chaque redirection HTTP. Les sources d'un bac à sable de démonstration sont en outre tenues à l'adresse à laquelle elles ont été vérifiées. L'organisation propre du déploiement, dont l'opérateur configure les sources, n'y est pas soumise.

## Chiffrement au repos et clés propres de l'organisation {: #encryption-at-rest-and-the-organizations-own-keys }

Le chiffrement sous une clé propre à l'organisation est disponible, et il reste désactivé tant que l'organisation ne l'active pas. Rien n'est chiffré sous une clé de l'organisation à moins qu'un administrateur de l'organisation n'en crée une.

**La clé de chiffrement de l'organisation** enveloppe les secrets de l'organisation, ses colonnes chiffrées et le texte des requêtes de son audit. Un administrateur de l'organisation la crée sous **Admin → Org Secrets → Org Key**, ou avec `PUT /admin/org-encryption`. Sans corps, Provisa génère la clé, qui n'est jamais affichée, et un corps `key_b64` fournit 32 octets de votre propre clé. `GET /admin/org-encryption` ne signale que son empreinte. Sans clé d'organisation, les données de l'organisation sont enveloppées avec la clé du déploiement (`encryption.provider` dans `provisa.yaml`). Un déploiement qui ne configure aucun fournisseur de chiffrement stocke les colonnes chiffrées et le texte des requêtes d'audit sans chiffrement ; les secrets ne sont jamais stockés en clair (voir [Secrets](secrets.md#provisas-built-in-store)).

**Le dossier de l'organisation** contient ses fichiers téléversés et déposés, les fichiers de déversement de son moteur et ses fichiers temporaires. Un administrateur de l'organisation active son chiffrement sous **Admin → Org Secrets → File folder encryption**, ou avec `PUT /admin/org-files` (`{"encrypted": true, "key_reference": "${secret:NAME}"}`). `POST /admin/org-files/generate-key` répond une seule fois avec une nouvelle clé de 256 bits, à conserver dans le coffre. La clé reste dans le coffre propre de l'organisation (AWS Secrets Manager, GCP Secret Manager, Azure Key Vault ou HashiCorp Vault). Provisa ne stocke que la référence, et gocryptfs garde chiffrés sur disque les fichiers du dossier sous cette clé. Cela requiert FUSE, donc un hôte ou conteneur Linux avec `/dev/fuse` ; sous macOS le paramètre est refusé.

Sur un déploiement auto-hébergé, qui exécute typiquement une organisation sur ses propres moteurs, activer les deux chiffre les secrets, fichiers, fichiers de déversement et fichiers temporaires de cette organisation sous ses clés :

- Le moteur DuckDB qu'exécute une organisation déverse dans le dossier de l'organisation.
- Les lignes qu'un filtre de lignes récupère et le code téléversé sont préparés dans le dossier de l'organisation.
- L'exécution tolérante aux pannes de Trino chiffre les données d'échange déversées avec une clé générée pour chaque requête et supprimée à la fin de celle-ci (`fault-tolerant-execution.exchange-encryption-enabled=true`). Provisa n'active pas le déversement sur disque hérité de Trino.
- Trino garde les catalogues de l'organisation, avec leurs identifiants, en mémoire et n'en écrit aucun sur le disque (`catalog.store=memory`) ; les réglages client SASL d'une source Kafka sont dans un fichier que seul Trino lit, par son utilisateur ou son groupe, en mémoire dans la pile de conteneurs (voir [Le moteur de fédération](#the-federation-engine-trino)).
- Un moteur de fédération PostgreSQL écrit ses fichiers temporaires là où ce serveur PostgreSQL les conserve, sous le chiffrement de stockage propre au serveur, et non dans le dossier de l'organisation.

### Plateformes hébergées partagées et dédiées {: #shared-and-dedicated-hosted-platforms }

La plateforme hébergée partagée isole les organisations de façon logique. Un seul déploiement les sert toutes, et les données de chaque organisation lui restent propres grâce à la gouvernance, à ses propres schémas, catalogues et groupes de ressources sur le moteur, à ses propres clés, à des clés par requête pour les données déversées du moteur, et au refus de ses sources sur les adresses privées de la plateforme. Elle est recommandée pour l'expérimentation et les petites entreprises. Une plateforme hébergée dédiée est séparée physiquement, avec ses propres machines, son propre réseau et ses propres magasins au service d'un seul client. Pour les charges de travail très sensibles ou réglementées, auto-hébergez Provisa dans votre propre périmètre, où vos propres opérateurs détiennent chaque clé et chaque hôte. Les plateformes hébergées n'ont pas de rapport SOC 2. Si vous avez besoin de SOC 2, nous recommandons l'auto-hébergement.

### Python dans le navigateur {: #python-in-the-browser }

Les onglets Python et Notebook d'Explore exécutent Python dans le navigateur du visiteur. Chaque lecture qu'ils font part vers le serveur en tant qu'utilisateur connecté, avec son rôle actif, son organisation et son environnement, et est gouvernée exactement comme la même instruction depuis n'importe quel autre client.

## Mode haute sécurité {: #high-security-mode }

`security.mode: high` dans `provisa.yaml` affirme une garantie : le backend de Provisa ne manipule jamais de données en clair. Chaque colonne qui compte est chiffrée à la source, et seul un client détenant la clé de déchiffrement peut la lire. Cette garantie a des conséquences qu'un déploiement doit prévoir.

**Ce que fait le mode :**

- **Les endpoints de données exigent une preuve de déchiffrement côté client.** Tout ce qui se trouve sous `/data/` renvoie 403 sauf si l'appelant présente l'en-tête `X-Provisa-KMS-Key`, la marque d'un client JDBC ou Python configuré pour déchiffrer localement. Un navigateur ou un consommateur REST en clair ne porte pas une telle clé et est refusé. Le contrôle est un refus par défaut sur toute l'arborescence : une route ajoutée demain est protégée le jour de sa publication, et une exemption doit être justifiée.
- **Les endpoints de métadonnées de schéma restent ouverts.** `/data/sdl`, `/data/introspection`, `/data/schema-version`, `/data/domains`, `/data/proto` et `/data/compile` ne renvoient aucune donnée de ligne, et un client doit lire le schéma (y compris les champs `@encrypted`) avant de pouvoir se connecter.
- **gRPC et Arrow Flight continuent de servir, sous la même preuve.** Ce sont les transports qu'utilisent réellement les clients qui chiffrent ; les fermer laisserait un déploiement haute sécurité sans protocole filaire. Un appel de données sur l'un ou l'autre doit porter la même clé KMS en métadonnées d'appel.
- **pgwire, Bolt et MCP ne démarrent pas.** Aucun des trois n'a de poignée de main par connexion capable de porter un contexte de déchiffrement. Un ensemble de lignes pgwire et un résultat Cypher circulent en clair, et un appel d'outil MCP remet ses résultats à un modèle sous forme de texte. Un port configuré pour l'un d'eux est refusé au démarrage plutôt que servi.
- **La garde des relations ne peut pas être contournée.** `ignore_relationships` et `relationship_guard: false` sont tous deux ignorés ; voir [Gouvernance des relations](#relationship-governance-v002).

**Vérifier qu'un déploiement est dans le mode :** le journal de démarrage le nomme, une requête `/data/sql` sans clé KMS répond 403 avec un message qui nomme le mode haute sécurité, et les ports pgwire, Bolt et MCP n'écoutent pas.

## Point d'ancrage d'approbation ABAC {: #abac-approval-hook }

Ce point d'ancrage de politique externe facultatif se déclenche avant l'exécution de la requête. Lorsqu'il est configuré, Provisa appelle votre moteur de politiques avec l'identité de l'utilisateur, les rôles, les tables, les colonnes et l'opération. La réponse détermine si la requête se poursuit. Une commande enregistrée avec **Nécessite une approbation** est soumise au même point d'ancrage avant chaque appel ; voir [Appels de commandes](#command-calls).

### Portée {: #scoping }

Le point d'ancrage ne se déclenche que lorsqu'une requête touche une table ou une source incluse ; toute autre requête s'exécute donc sans surcoût.

| Configuration | Effet |
| -------- | -------- |
| `auth.approval_hook.scope: all` | Chaque table enregistrée déclenche le hook |
| `sources[].approval_hook: true` | Toutes les tables de cette source déclenchent le point d'ancrage |
| `tables[].approval_hook: true` | Cette table déclenche le point d'ancrage |

L'indicateur d'une table ou d'une source se définit aussi dans l'UI d'administration, sous **Nécessite une approbation** :

- Pour une table, dans la section **API** de son formulaire. Il faut `table_registration`.
- Pour une source, dans la section **Gouvernance** de son formulaire. Il faut `source_registration`.

Le formulaire de la table indique quand l'indicateur de sa source ou `scope: all` couvre déjà la table. Les deux formulaires indiquent quand aucun hook n'est configuré. Un indicateur défini avant cela est conservé, et s'applique dès qu'un hook est configuré. Le hook lui-même se définit uniquement dans la configuration.

Un indicateur enregistré prend effet immédiatement, comme une configuration appliquée, et est consigné dans l'historique des modifications. Dans l'API d'administration, c'est `approvalHook` sur `tables`, `sources`, `updateTable`, `createSource`, `updateSource` et `updateSourceAllowedDomains` ; voir [Admin GraphQL](admin-graphql.md). Un enregistrement qui l'omet garde l'indicateur stocké, et null est refusé.

Une table couverte déclenche le hook sur chaque protocole, en lecture et en écriture, et quand elle est lue à travers une vue. Pour les lignes envoyées à `POST /data/ingest/{source}/{table}`, la question est posée avant qu'aucune ne soit écrite. Pour une instruction qui ne lit aucune table enregistrée, comme `SELECT 1`, aucune question n'est posée.

Pour `CREATE TABLE … AS SELECT`, la question est posée une fois, comme `mutation`, avant l'exécution de sa requête. `tables` liste les tables que la requête lit par leur id, et la nouvelle table sous la forme `source.schema.table`, car elle n'a pas encore d'id. La nouvelle table est couverte par l'indicateur de sa source ou par `scope: all` ; la question est donc posée même si la requête ne lit aucune table. Un filtre qui doit s'appliquer à la nouvelle table fait refuser l'instruction ; un filtre qui nomme une table lue par la requête s'applique à cette table.

Tant qu'un hook est défini, rien de ce que Provisa conserve n'est répondu sans demander, sauf si vous activez les [approbations mémorisées](#remembered-approvals). La répétition d'une instruction préparée est redemandée, de même qu'une requête dont la réponse est dans le cache de réponses. Dans un environnement dont les mutations sont Reversible, une mutation est demandée une fois, comme `mutation`. La lecture des lignes qu'elle modifierait en fait partie, porte le même filtre ajouté et n'est pas redemandée.

La construction d'une vue matérialisée sur une table couverte est demandée comme `build`. Votre politique doit autoriser `build`. Si elle refuse les opérations qu'elle ne connaît pas, ces vues ne sont plus rafraîchies et sont lues à travers leurs définitions.

### Protocoles {: #protocols }

Trois transports sont pris en charge :

| Type | Cas d'usage | Champ de configuration |
| ------ | ---------- | ------------- |
| `webhook` | Tout service de politique compatible HTTP (OPA, personnalisé) | `url` |
| `unix_socket` | OPA ou sidecar de politique sur la même machine | `socket_path` + `url` |
| `grpc` | Service de politique co-localisé à haut débit | `url` (host:port) |

Le transport gRPC utilise le contrat `provisa.auth.ApprovalService` défini dans `provisa/auth/approval.proto`. Implémentez ce service dans votre moteur de politiques :

```proto
service ApprovalService {
  rpc Evaluate (ApprovalRequest) returns (ApprovalResponse);
}

message ApprovalRequest {
  string user = 1;
  repeated string roles = 2;
  repeated string tables = 3;
  repeated string columns = 4;
  string operation = 5;
  map<string, string> session_vars = 6;
  string command = 7;         // a command call's name; empty for a query
  string arguments_json = 8;  // a command call's arguments as a JSON object
}

message ApprovalResponse {
  bool approved = 1;
  string reason = 2;
  string additional_filter = 3;  // a condition on the rows; empty for none
}
```

Le canal gRPC est persistant, avec un canal par instance de Provisa réutilisé pour tous les appels vers cet endpoint du point d'ancrage.

#### Garder la connexion ouverte {: #keeping-the-connection-open }

Chaque question envoyée par `webhook` ou `unix_socket` porte un nouvel identifiant aléatoire dans l'en-tête `X-Provisa-Question-Id`. Renvoyez-le dans le même en-tête de la réponse, et Provisa garde la connexion pour les questions suivantes au lieu d'en ouvrir une à chaque fois. Pour un service Flask, où `is_allowed` est votre politique :

```python
@app.post("/evaluate")
def evaluate():
    return {"approved": is_allowed(request.json)}, {"X-Provisa-Question-Id": request.headers["X-Provisa-Question-Id"]}
```

Renvoyer l'en-tête est facultatif :

| Le `X-Provisa-Question-Id` de la réponse | Effet |
| -------- | -------- |
| L'identifiant de la question | La réponse est utilisée, et la connexion est gardée |
| Absent | La réponse est utilisée, et la connexion est fermée |
| Tout autre identifiant, sur une connexion gardée | La réponse n'est pas utilisée, la connexion est fermée, et Provisa repose la question sur une nouvelle connexion |
| Tout autre identifiant, sur une nouvelle connexion | La réponse n'est pas utilisée, et la politique `fallback` s'applique |

Renvoyez l'identifiant dans chaque réponse ou dans aucune, une seule fois et inchangé : une réponse qui le répète, ou en change la casse, ne nomme pas la question. Une réponse sans lui sur une connexion gardée n'est pas utilisée, et Provisa repose la question sur une nouvelle connexion. Il la repose aussi quand le service a fermé une connexion gardée avant de répondre, donc votre service peut voir la même question deux fois.

Une connexion gardée n'est plus réutilisée après 30 secondes sans question, ni une fois qu'elle a 60 secondes. Un changement d'adresse ou de certificat du service est remarqué dans ce délai. Les autorités de certification auxquelles Provisa fait confiance sont lues une seule fois, donc redémarrez Provisa après les avoir modifiées.

### Requête / réponse {: #request-response }

Les trois transports portent la même charge utile :

| Champ | Type | Description |
| ------- | ------ | ------------- |
| `user` | string | L'utilisateur authentifié ; `anonymous` là où aucune connexion n'est configurée (pgwire et Bolt donnent le nom que le client a envoyé), ou un lecteur système nommé pour le travail propre du serveur. Jamais vide. Voir [Au nom de qui la question est posée](#who-is-asked-as) |
| `roles` | string[] | Le rôle Provisa au titre duquel la requête agit |
| `tables` | string[] | Les ID des tables que la requête lit ou écrit, y compris les tables derrière une vue et les tables dont la table hub, de valeurs, de liens ou d'arêtes d'une entité tire ses valeurs |
| `columns` | string[] | Les noms enregistrés des colonnes que la requête lit ou écrit, y compris celles utilisées seulement dans un filtre ou un tri |
| `operation` | string | `"query"`, `"mutation"`, `"build"` pour la construction d'une vue matérialisée, ou `"command"` pour un appel de commande |
| `command` | string | Le nom de la commande pour un appel de commande ; vide pour une requête |
| `arguments` | object | Les arguments avec lesquels une commande est appelée ; vide pour une requête |

Les transports webhook et Unix socket échangent du JSON, avec `command` et `arguments` comme clés. Sur gRPC, les arguments voyagent sous forme du texte JSON `arguments_json`. La réponse doit inclure `approved` et peut inclure `reason` (string) et `additional_filter` (string). Seul le booléen JSON `true` approuve. Toute autre valeur, comme `"true"` ou `1`, est un refus qui le dit, quelle que soit la valeur de `fallback`. Un corps qui n'est pas un objet JSON est aussi un refus.

Une requête refusée est rejetée avec 403 et le code `data.approval_denied`. Le motif figure dans le message.

### Au nom de qui la question est posée {: #who-is-asked-as }

Les lignes sont souvent lues après la fin de la requête qui les voulait. `user` est alors la personne pour qui la lecture est faite :

- Chaque interrogation d'une requête en direct pose la question au nom de son abonné. Une personne que votre politique refuse après son abonnement ne reçoit plus de lignes. Chaque interrogation figure aussi dans le journal d'audit des requêtes au nom de cette personne.
- Une mutation conservée dans un environnement Reversible pose la question au nom de la personne qui l'a envoyée.
- Le travail qu'une requête laisse tourner en arrière-plan, comme une exécution de découverte, pose la question au nom de la personne qui l'a lancé.
- Un déclencheur planifié pose la question en tant que `scheduler:<trigger id>`, et la relation planifiée vérifie en tant que `scheduler:relationships:kind_checks`.

Une lecture faite pour personne est demandée sous un nom fixe, que votre politique peut autoriser ou refuser :

| `user` | Ce qui est lu |
| -------- | -------- |
| `system:view-refresh` | Les lignes qu'une vue matérialisée stocke, pour chaque lecteur. C'est le cas même quand la requête d'une personne a lancé le rafraîchissement |
| `system:build-check` | Ce qu'une vérification des lignes d'une construction demande au service de qualité des données de Provisa |
| `system:live-output` | Les lignes qu'une requête en direct envoie à un topic Kafka configuré |
| `system:profiler` | L'exécution planifiée d'une source Data Profiler |
| `system:fake-checks` | Les vérifications planifiées de ce que révèlent les valeurs fictives |
| `system:model-build` | Ce qu'une construction du modèle mesure pour les colonnes masquées par des valeurs fictives |
| `system:metadata-export` | Les résultats de qualité des données qu'une publication planifiée envoie à un catalogue de données |
| `system:demo-data` | Les profils et les lignes générées d'une démo |
| `system:startup` | La lecture qu'un worker fait avant de se déclarer prêt |

Une politique qui n'autorise que les utilisateurs qu'elle connaît doit autoriser ces noms, sinon le travail s'arrête là où le hook couvre une table. Une connexion dont le nom d'utilisateur est égal à l'un de ces noms est jugée comme ce nom, donc n'attribuez pas un tel nom d'utilisateur.

Provisa ne pose jamais la question avec un `user` vide. Une lecture qui ne nomme ni une personne ni un lecteur système est refusée et journalisée comme une erreur, même si `fallback` vaut `allow`.

### Filtres ajoutés {: #added-filters }

`additional_filter` est une condition SQL sur une ligne, comme `region = 'east'`. Omettez-la, ou envoyez `null`, pour n'en ajouter aucune.

La condition s'applique à chaque table couverte que l'instruction lit ou écrit, dans chaque branche, sous-requête et vue, et elle limite les lignes qu'une écriture peut toucher. Chaque partie reliée par `AND` est appliquée séparément. Pour appliquer une partie à une seule table, qualifiez ses colonnes avec le nom enregistré de la table, avec ou sans son domaine : `orders.region = 'east'` ou `sales.orders.region = 'east'`. Un alias que l'instruction donne à une table n'est pas un nom que le filtre peut utiliser.

Une table dans une sous-requête du filtre est toujours la table enregistrée de ce nom. Une CTE ou une table temporaire à laquelle l'appelant donne le même nom n'est jamais lue à sa place. Écrivez le domaine, comme dans `sales.payments`, quand deux domaines ont une table du même nom.

La requête est refusée quand le filtre ne peut pas s'appliquer :

- Une table couverte de l'instruction n'a pas une colonne que le filtre lit, et le filtre ne nomme pas sa table. Avec `scope: all`, une vue est aussi une table couverte.
- Le filtre nomme une table que l'instruction ne lit pas.
- Une table couverte est lue à travers une vue servie à partir de ses propres lignes stockées : une vue bitemporelle, une vue d'une transformation de colonne ou d'une commande de code, ou une copie qu'une autre région conserve. Cela s'applique même si l'instruction lit aussi la table directement.
- Les valeurs d'une table couverte sont lues depuis la table hub, de valeurs, de liens ou d'arêtes d'une entité, ou sur les pages d'entités d'un intendant (paires refusées, blocs trop grands, conflits d'alias, suggestions d'alias, explications de noms).
- Le filtre n'est pas une condition : une instruction, plusieurs instructions, une valeur, un agrégat, ou une condition avec un paramètre comme `$1`.
- Une sous-requête du filtre lit un nom qu'aucune table enregistrée ne porte, ou que plusieurs portent.
- Une sous-requête du filtre lit la ligne extérieure. `id IN (SELECT order_id FROM sales.payments)` fonctionne ; `EXISTS (SELECT 1 FROM sales.payments p WHERE p.order_id = orders.id)` non.
- La requête est un `build`, dont les lignes sont stockées pour chaque lecteur, ou une `command`.

### Appels de commandes {: #command-calls }

Une commande dont `requires_approval` est activé (l'interrupteur **Nécessite une approbation** du formulaire de commande) passe par le point d'ancrage avant chaque appel, sur toutes les surfaces. Elle ne s'exécute que si le point d'ancrage l'approuve. La requête porte `operation: "command"`, le nom de la commande et ses arguments ; `tables` et `columns` sont vides.

```json
{
  "user": "dana@example.com",
  "roles": ["analyst"],
  "tables": [],
  "columns": [],
  "operation": "command",
  "command": "create_issue",
  "arguments": {"input": {"title": "Crash on save"}}
}
```

Deux refus, tous deux 403 :

- `functions.approval_unavailable` : aucun point d'ancrage n'est configuré. Contrairement à une requête, une commande qui a besoin d'une approbation ne passe jamais sans lui.
- `functions.approval_denied` : le hook n'a pas approuvé, ou il a ajouté un filtre, qu'une commande ne peut pas porter. Le motif figure dans le message.

### Approbations mémorisées {: #remembered-approvals }

Vous pouvez faire mémoriser par Provisa les réponses du service pendant un court instant, afin que la même requête de la même personne ne soit pas redemandée pendant ce délai. C'est désactivé par défaut. Activez-le sous **Admin > Security > Approval Hook**, où il commence à 5 secondes.

La durée est le paramètre `auth.approval_hook.remember_s`, en secondes entières. À 0, c'est désactivé ; elle peut être réglée de 1 à 60. Elle se trouve aussi dans la carte Sécurité de la page des paramètres. Pour un déploiement sans valeur enregistrée, définissez la variable d'environnement `PROVISA_APPROVAL_HOOK_REMEMBER_S` ou mettez `remember_s` dans le bloc du hook. Une valeur enregistrée l'emporte sur la variable d'environnement, qui l'emporte sur le fichier de configuration.

```yaml
auth:
  approval_hook:
    type: webhook
    url: "http://opa.internal:8181/v1/data/provisa/allow"
    remember_s: 5       # 0 (the default) asks the service for every query
```

Une modification enregistrée ne demande pas de redémarrage. Le processus serveur qui l'enregistre l'utilise dès la requête suivante, et les autres la prennent en compte en quelques secondes.

Lorsqu'il est activé, votre service d'approbation ne voit plus chaque requête, et une modification que vous apportez au service peut mettre jusqu'à `remember_s` secondes à prendre effet. La page l'indique à côté du réglage.

Ce qui est mémorisé, et pour quoi :

- Une réponse n'est réutilisée que pour une question identique en tout ce qui est envoyé au service : `user`, `roles`, `tables`, `columns`, `operation` et les valeurs de session. Pour une autre colonne ou une autre personne, la question est posée.
- Seules les requêtes sont mémorisées. Une mutation, un `build` et un appel de commande sont demandés à chaque fois.
- Un refus est mémorisé aussi longtemps qu'une approbation.
- Le `additional_filter` d'une approbation est mémorisé avec elle et appliqué chaque fois que l'approbation est utilisée.
- Une réponse que le service n'a pas donnée n'est jamais mémorisée : la réponse `fallback` pour un service indisponible, trop lent ou derrière un disjoncteur ouvert ne sert que pour cette requête.
- Les réponses sont conservées dans la mémoire de chaque processus Provisa. Une modification de la configuration du hook repart sans aucune réponse mémorisée, de même qu'une modification de `remember_s`.

Le journal d'audit des requêtes indique quand une instruction a été laissée passer, ou refusée, sur une réponse mémorisée : sa colonne `enforced` contient `"approval": "remembered"`.

### Délai et repli {: #timeout-and-fallback }

```yaml
auth:
  approval_hook:
    type: grpc          # webhook | grpc | unix_socket
    url: "localhost:50051"
    timeout_ms: 500     # default 500
    fallback: deny      # allow | deny — applied on timeout or error
    scope: ""           # "" = use per-table/per-source flags; "all" = every registered table
```

En cas de délai dépassé ou d'erreur de transport, la politique `fallback` s'applique. Le délai par défaut est de 500 ms, donc un hook qui met plus longtemps à répondre n'a pas répondu. Avec `fallback: allow`, une telle requête s'exécute alors comme si le hook l'avait approuvée, sans filtre ajouté, même si le hook l'aurait refusée. Réglez `timeout_ms` au-dessus de la réponse la plus lente que vous attendez, ou gardez `fallback: deny`.

Une requête a aussi sa propre limite de temps, définie pour le protocole par lequel elle est arrivée. Si elle expire avant que le hook ait répondu, la requête se termine sur son délai : la réponse tardive n'est pas utilisée, ni la politique `fallback`.

Un circuit breaker empêche un endpoint de hook lent de bloquer chaque requête. Il s'ouvre après 5 échecs consécutifs, et la politique `fallback` répond tant qu'il est ouvert. Après 30 secondes, un appel est laissé passer à titre d'essai : s'il réussit, le breaker se ferme, et s'il échoue, le breaker s'ouvre pour 30 secondes de plus.

### Exemple de configuration {: #configuration-example }

```yaml
auth:
  approval_hook:
    type: webhook
    url: "http://opa.internal:8181/v1/data/provisa/allow"
    timeout_ms: 300
    fallback: deny

sources:
  - id: analytics_pg
    approval_hook: true   # all tables on this source require hook approval

tables:
  - id: salary_data
    approval_hook: true   # this table always requires hook approval
```

## Secrets

Les identifiants utilisent la syntaxe `${env:VAR_NAME}`, résolue à l'exécution. Les mots de passe ne sont jamais stockés dans la base de données de configuration.

Pour le service de secrets complet (coffres, syntaxe des références et fournisseurs) voir [Secrets](secrets.md).
