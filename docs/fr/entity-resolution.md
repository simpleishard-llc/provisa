# Résolution d'entités et données de référence {: #entity-resolution-and-master-data }

Salesforce appelle une entreprise Acme Corp. Votre ERP l'appelle ACME Holdings. La résolution d'entités décide qu'il s'agit d'une seule entreprise et donne aux deux enregistrements une seule clé, si bien qu'une requête peut passer de l'un des systèmes à l'autre.

Provisa inclut une résolution d'entités fondée sur des règles, avec des contrôles d'intendance limités. Elle se suffit à elle-même : vous n'avez besoin d'aucun système externe de gestion des données de référence (MDM) pour résoudre des entités, les interroger ou publier des golden records. Si vous en exploitez déjà un, vous traduisez ses décisions dans [une table](#the-canonical-mdm-crosswalk-table) et Provisa les utilise en premier.

Vous créez une entité à partir d'un terme du glossaire. La page [Ontologie](ontology.md#entity-settings) est la référence de ses paramètres, et [GLEIF et Wikidata](entities-gleif-wikidata.md) en construit une à partir de registres publics.

## Les tables que construit Provisa {: #the-tables-provisa-builds }

Prenons une entité nommée `company`, alimentée par une table `accounts` du domaine `crm` et une table `vendors` du domaine `erp`. Le domaine `sales` a adopté ses golden records.

![Modèle d'entité : les tables accounts et vendors alimentent chacune la table de liens de leur domaine, les deux tables de liens se joignent au hub company sur hub_key, la table des valeurs se joint au hub sur hub_key, et les tables de liens se joignent au golden record et à la vue adoptée à partir de lui par le même hub_key. Une table de crosswalk MDM canonique facultative, en pointillés, alimente les tables de liens](images/entity-model.svg)

| Table | Nom | Ce qu'elle contient |
| --- | --- | --- |
| Tables sources | Le leur | Vos enregistrements. Provisa les lit et n'y change rien. |
| Table de liens, une par domaine | `<domain>_entity_links`, dans ce domaine | Une ligne pour chaque nom, identifiant ou clé sur lequel un enregistrement source est apparié, avec le `hub_key` de son enregistrement |
| Hub, un par entité | Le nom de l'entité, dans le domaine Entités | Une ligne et un `hub_key` par chose réelle |
| Table des valeurs, une par entité | `<entity>__values`, dans le domaine Entités | Les noms, identifiants et valeurs d'attribut conservés pour chaque ligne du hub, et les tables sources avec une ligne rapprochée d'elle |
| Golden record, un par entité | `<entity>__golden`, dans le domaine Entités | Une ligne par enregistrement en service, avec ses sources et une colonne pour chaque type d'identifiant et chaque attribut. C'est une vue du hub et de la table des valeurs, qui ne stocke rien |
| Golden records adoptés | Le nom que vous leur donnez, dans le domaine qui les adopte | Les mêmes lignes, stockées dans une vue matérialisée qui appartient au domaine |
| Table de crosswalk MDM canonique, seulement avec un MDM externe | Votre vue ou votre table, dans votre domaine | Les décisions du MDM : quels enregistrements sources sont la même chose |

Le hub et le golden record sont deux choses différentes. Le hub a une ligne par chose réelle et dit qu'elle existe. Le golden record, ce sont les valeurs choisies pour cette chose.

Un domaine dont les [relations](ontology.md#relationship-kinds) relient les enregistrements d'une entité à ceux d'une autre reçoit aussi `<domain>_entity_edges`. Chacune de ses lignes joint deux clés du hub.

La table de liens est la jointure entre vos enregistrements et tout le reste. Son `hub_key` atteint le hub, et la même clé atteint le golden record :

```sql
SELECT a.id, a.name, g.display_name
FROM "crm"."accounts" AS a
JOIN "crm"."crm_entity_links" AS l
  ON l.entity = 'company'
  AND l.source_ref = 'accounts.name'
  AND l.raw_value = a.name
  AND l.match IN ('exact', 'name')
JOIN "entities"."company__golden" AS g ON g.hub_key = l.hub_key
ORDER BY a.id
```

`source_ref` nomme la colonne d'où un lien a été lu. La condition sur `match` garde les liens qui ont fait d'un enregistrement une partie de l'entité, car la table liste aussi les correspondances proches qui ne l'ont pas fait.

La jointure se fait par valeur. Si deux comptes partagent un nom mais appartiennent à des enregistrements différents, une jointure sur le nom renvoie les deux enregistrements pour chaque compte. Quand une table a une colonne d'identifiant qui alimente l'entité, joignez plutôt sur cette colonne, comme le fait la relation propre de Provisa entre la table et le hub.

Ce sont toutes des tables gouvernées ordinaires. Elles suivent vos droits de domaine et de table, et une valeur lue dans une source que vous ne pouvez pas voir en entier vous est masquée.

### Relations vers le golden record {: #relationships-to-the-golden-record }

Provisa relie chaque table source au hub et au golden record par la table de liens, et relie le hub au golden record. Chaque relation a sa réciproque. GraphQL, Cypher et SPARQL les suivent comme n'importe quelle autre :

```cypher
MATCH (a:Crm:Accounts)-[:IS_COMPANY_GOLDEN]->(g) RETURN a.name, g.displayName
```

La requête SQL ouverte depuis la relation d'une table source vers le hub ou le golden record nomme ses colonnes :

- les colonnes de la ligne source ;
- `rung`, `match`, `score` et `seen_at` de la table de liens, qui disent comment la ligne a été appariée ;
- les colonnes du golden record, chacune avec le préfixe `golden_`, comme `golden_email` ;
- `first_seen`, `last_seen` et `retired` du hub.

Les colonnes du golden record sont vides pour une ligne dont l'enregistrement est retiré ou exclu. Les colonnes du hub montrent toujours ses dates et s'il est retiré.

La colonne `sources` du golden record liste les tables qui ont une ligne rapprochée de l'enregistrement, comme `accounts, vendors`. Une table est listée même quand aucune de ses valeurs n'a été choisie. Un document qui ne fait que mentionner l'entité n'est pas listé. Dans `<entity>__golden`, chaque lecteur ne voit que les tables dont il peut lire une colonne liée. Une vue adoptée stocke la liste complète : c'est donc son propriétaire qui décide qui peut lire cette colonne.

Un rôle ne voit une relation que s'il peut lire ses deux extrémités et la table de liens, et il ne lit à travers le golden record que les noms et valeurs qu'il peut lire dans le hub et dans la table des valeurs.

## Comment les enregistrements sont appariés {: #how-records-match }

Provisa essaie d'abord les preuves les plus fortes. Une étape ultérieure peut ajouter un enregistrement non apparié à un groupe, mais elle ne fusionne jamais deux groupes qu'une étape antérieure a formés.

1. **Relations d'identité.** Deux lignes jointes par une [relation d'identité](ontology.md#relationship-kinds) confirmée sont un seul enregistrement. Les lignes d'une [table de crosswalk MDM canonique](#the-canonical-mdm-crosswalk-table) s'appliquent ici aussi.
2. **Identifiants.** Des valeurs égales d'un même type, comme un LEI ou une adresse e-mail, correspondent exactement.
3. **Noms et alias.** Les noms sont comparés une fois retirés la casse, la ponctuation, les accents et les suffixes juridiques. « Acme Corp » et « ACME, Inc. » deviennent tous deux `acme`. Un alias est apparié comme le nom qu'il représente.

Certaines preuves sont trop faibles pour fusionner. Fixez un seuil d'appariement approximatif et les noms similaires sont notés et listés ; fixez un seuil de nom courant et un nom partagé par trop de lignes est listé lui aussi. Une relation d'identité que personne n'a confirmée ne produit elle aussi que des candidats notés. Aucun d'eux n'est jamais fusionné. Les intendants voient les noms similaires dans l'onglet **Revue des alias**, et en accepter un en fait un alias.

Des identifiants différents tiennent les enregistrements à part. Quand deux enregistrements d'un même domaine ont des valeurs différentes du même type d'identifiant, ils restent séparés quoi qu'ils partagent par ailleurs, id maître compris. **Santé du contexte** liste chaque paire sous **Conflits d'identifiants**.

Chaque lien garde dans sa colonne `rung` la preuve qui l'a placé :

| `rung` | Le lien a été placé par |
| --- | --- |
| `locator` | Une relation d'identité ou la table de crosswalk MDM canonique |
| `identifier` | Un identifiant égal |
| `key` | La clé de référence d'une [entité à clé](ontology.md#resolved-and-keyed-entities) |
| `name` | Un nom ou un alias |
| `probabilistic` | Un score seulement. Le lien est un candidat et rien n'a été fusionné |
| `unresolved` | Rien. L'enregistrement est seul, ou non apparié dans une entité fermée |

## Ce que contrôle un intendant {: #what-a-steward-controls }

La gouvernance des entités dans Provisa est limitée. Elle couvre les règles qui décident d'un appariement et reste en deçà de ce qu'on attend d'un MDM.

| Un intendant peut | Effet |
| --- | --- |
| Confirmer quelles colonnes sont des noms et des [identifiants](ontology.md#identifier-kinds-and-foreign-keys) | Seules les colonnes confirmées sont appariées |
| Confirmer des [relations d'identité](ontology.md#relationship-kinds) | Les lignes qu'elles joignent deviennent un seul enregistrement |
| Classer les [sources canoniques](ontology.md#closed-entities-and-canonical-sources) | La source la mieux classée liée à un enregistrement lui donne son nom |
| Fermer une entité | Seules les sources canoniques créent des enregistrements. Les autres lignes se lient à l'un d'eux ou restent non appariées |
| Ajouter des [alias](ontology.md#alias-columns), et des noms qui ne correspondent jamais | La prochaine actualisation les applique |
| Exclure un lien ou un enregistrement entier | Il reste exclu à chaque actualisation jusqu'à ce que l'exclusion soit annulée |

L'onglet **Correspondance** de l'entité liste ses exclusions et les annule. Vous en créez une via l'API d'administration, ou en approuvant une demande qu'un client IA a faite par MCP.

**Mise à niveau depuis 0.1.0-alpha.521 ou antérieur.** Ces versions formaient `hub_key` à partir de la valeur propre de l'enregistrement. Les clés sont désormais aléatoires : une décision enregistrée contre une ancienne clé ne correspond à aucun enregistrement, et Provisa la supprime au premier démarrage après la mise à niveau. Vous perdez les liens et enregistrements exclus, les relations exclues entre enregistrements, et les décisions sur l'endroit où un texte mentionne un enregistrement. Ce que vous aviez exclu revient à la prochaine actualisation. Avant la mise à niveau, notez les exclusions de l'onglet **Correspondance** de chaque entité, puis recréez-les ensuite.

Certaines choses que vous pourriez attendre d'un MDM sont absentes :

- Les appariements ne sont pas approuvés un par un. Les règles s'appliquent à chaque enregistrement à chaque actualisation.
- Personne n'écrit un enregistrement maître à la main. Chaque valeur du golden record est lue dans une source et choisie par une règle.
- `hub_key` n'est pas un id maître doté d'un historique de fusions. C'est une valeur aléatoire que Provisa crée pour l'enregistrement et conserve d'une actualisation à l'autre. Un enregistrement peut tout de même recevoir une autre clé quand il fusionne avec un autre ou gagne une valeur. Joignez dessus, mais ne le stockez pas dans un autre système comme id permanent. Quand deux enregistrements n'en font plus qu'un, la ligne du hub qui n'est plus utilisée est marquée `retired`.
- Rien n'est réécrit dans vos systèmes sources.

Si vous en avez besoin, exploitez un MDM et laissez Provisa le lire.

## Avec un MDM externe {: #with-an-external-mdm }

Intégrer un MDM externe, c'est traduire ses tables de crosswalk dans la table de crosswalk canonique de Provisa. Provisa s'en sert pour construire les tables de liens, qui relient chaque enregistrement source à son enregistrement du hub. Vous obtenez ainsi un modèle lié unique sur l'ensemble de vos sources. Provisa peut aider à écrire la traduction, mais pas toujours.

Enregistrez la base de données du MDM comme source, comme n'importe quelle autre. Provisa la lit et n'y écrit jamais.

### La table de crosswalk MDM canonique {: #the-canonical-mdm-crosswalk-table }

La table de crosswalk MDM canonique a une ligne pour chaque enregistrement source que connaît le MDM. Les lignes ayant les mêmes `entity` et `master_id` sont un seul enregistrement.

| Colonne | Ce qu'elle contient |
| --- | --- |
| `entity` | Le nom de l'entité, comme `company` |
| `master_id` | L'id du MDM pour la chose réelle |
| `source` | L'id de la source où se trouve l'enregistrement, ou `__derived__` pour un enregistrement d'une vue |
| `table` | Le nom de la table, tel que vous l'écrivez en SQL |
| `columns` | Les colonnes qui identifient la ligne, sous forme de tableau JSON de noms |
| `keys` | Leurs valeurs dans le même ordre, sous forme de tableau JSON |

Vous l'écrivez en général comme une vue sur le crosswalk propre du MDM. Sur la page **Tables**, ouvrez la vue, modifiez-la et activez **Correspondance MDM** dans sa section **API**. Dans `config.yaml`, mettez `mdm_mapping: true` sur la vue. Provisa vérifie les colonnes à l'enregistrement et nomme celles qui manquent.

Vous pouvez marquer plus d'une table, par exemple une par MDM. Rien n'est déclaré sur l'entité : chaque table marquée est lue pour chaque entité que nomment ses lignes.

`columns` peut nommer n'importe quelles colonnes qui identifient une ligne, pas seulement la clé de la table. Chaque clé est comparée selon le type de sa colonne, si bien que `1007` et `"1007"` trouvent la même ligne d'une colonne entière. Une clé qui vaut `null` ne correspond à rien.

Écrivez les clés de texte avec les caractères eux-mêmes. Dans une chaîne, seuls `\"`, `\\` et `\/` sont lus comme des échappements, et une ligne qui utilise `\n` ou `\u00e9` n'est pas appliquée.

### Laisser la découverte écrire la vue {: #let-discovery-write-the-view }

Créez d'abord l'entité, avec au moins deux tables qui l'alimentent, et enregistrez la table de crosswalk du MDM. Ouvrez ensuite **Relations**, appuyez sur **Découvrir**, et lancez-la sur les domaines qui les contiennent.

Au-dessus des suggestions de l'exécution, Provisa nomme chaque table qui ressemble à la table de crosswalk d'un MDM externe. Il se fonde sur les clés de la table, pas sur son nom. Trois conditions doivent être remplies :

- ses clés appartiennent à au moins deux tables qui alimentent l'entité
- chaque clé apparaît à peu près une fois
- les enregistrements qu'elle associe concordent sur un nom ou un identifiant

Une liste de commandes, ou d'entreprises et de leurs sociétés mères, ne passe pas. Une table dont les clés sont hachées ou aléatoires non plus, car elles ne correspondent à aucun enregistrement.

Appuyez sur **Examiner la vue** pour voir :

- comment se lisent les clés de chaque système, avec un exemple. Provisa gère les zéros de tête, un texte fixe placé devant, plusieurs colonnes de clé dans un seul texte, et le nom du système écrit dans la clé
- le SQL, que vous pouvez modifier
- combien de lignes trouvent leur enregistrement, et des échantillons de celles qui n'en trouvent pas
- les systèmes du MDM qui ne sont associés à aucune table de l'entité

Si les clés d'un système conviennent aussi bien à deux tables, Provisa montre les deux et vous choisissez. Si vous modifiez le SQL, appuyez sur **Recompter** avant de créer la vue. **Créer la vue** l'enregistre dans le domaine de la table du MDM avec **Correspondance MDM** activée. La prochaine construction de l'entité la lit.

### Lignes non appliquées {: #rows-that-are-not-applied }

Provisa ne devine jamais. **Santé du contexte** liste chaque ligne qu'il n'a pas pu appliquer sous **Lignes du crosswalk MDM non appliquées**, avec l'un de ces motifs :

| Motif | Ce qu'il faut corriger |
| --- | --- |
| Ne nomme aucune entité en service | `entity` est vide, ou ne nomme aucune entité en service, par exemple parce qu'il est mal orthographié |
| Pas d'id maître | `master_id` est vide |
| Aucune table de ce nom n'alimente l'entité | Aucune table de ce nom dans cette source n'alimente l'entité |
| Pas de telles colonnes dans la table | `columns` n'est pas un tableau de noms de colonnes de la table |
| Ses clés ne peuvent pas être lues | `keys` n'est pas un tableau avec une valeur pour chaque colonne |
| Aucune ligne n'a ces clés | La table ne contient pas un tel enregistrement |
| Plusieurs lignes ont ces clés | Les colonnes n'identifient pas une seule ligne |
| Les MDM sont en désaccord sur cet enregistrement | Deux tables marquées connaissent toutes deux deux enregistrements, et une seule dit qu'ils sont les mêmes. Aucune n'est appliquée à ces enregistrements |

Une ligne appartient à l'entité qu'elle nomme. Si `entity` est vide ou mal orthographié, la ligne n'appartient à aucune et n'est pas appliquée. Elle est listée une fois, sous l'entité qu'elle nomme, ou sous **Aucune entité** quand `entity` est vide. Une ligne n'est listée qu'après l'actualisation d'une entité : sans entité en service, rien n'est listé.

### Un exemple détaillé {: #a-worked-example }

Salesforce contient le compte 1007, Acme Corp. NetSuite contient le fournisseur américain 88, ACME Holdings. Ce sont les sources `crm` et `erp`. Leurs noms se normalisent en `acme` et `acme holdings`, si bien qu'aucune règle ne les joint. Les deux systèmes contiennent aussi Globex, qui correspond par le nom.

```yaml
glossary_terms:
- name: company
  definition: A company we sell to or buy from.
  approve: true
  domains: [crm, erp]
  entity:
    groundings:
    - { table: accounts, column: name, role: name }
    - { table: vendors, column: name, role: name }
    canonical:
    - { table: accounts, column: name }
```

Le MDM en sait davantage. Son propre crosswalk, `mdm.customer_xref`, donne aux deux enregistrements Acme un seul id maître. Il écrit les deux colonnes de clé d'un fournisseur comme un seul texte avec `|` entre elles :

| master_id | system | record_key |
| --- | --- | --- |
| M-1 | salesforce | 1007 |
| M-1 | netsuite | US\|88 |

#### Une clé encodée {: #an-encoded-key }

Cette vue découpe le texte et nomme les colonnes :

```sql
SELECT 'company' AS entity, x.master_id,
       'crm' AS source, 'accounts' AS "table",
       '["id"]' AS "columns",
       '[' || x.record_key || ']' AS "keys"
FROM "mdm"."customer_xref" AS x
WHERE x.system = 'salesforce'
UNION ALL
SELECT 'company', x.master_id,
       'erp', 'vendors',
       '["country","vendor_no"]',
       '["' || split_part(x.record_key, '|', 1) || '",'
            || split_part(x.record_key, '|', 2) || ']'
FROM "mdm"."customer_xref" AS x
WHERE x.system = 'netsuite'
```

Elle donne la table de crosswalk MDM canonique :

| entity | master_id | source | table | columns | keys |
| --- | --- | --- | --- | --- | --- |
| company | M-1 | crm | accounts | ["id"] | [1007] |
| company | M-1 | erp | vendors | ["country","vendor_no"] | ["US",88] |

#### Une clé hachée {: #a-hashed-key }

Certains MDM stockent un hachage de la clé, ici dans `mdm.customer_xref_hashed` :

| master_id | system | record_hash |
| --- | --- | --- |
| M-1 | netsuite | c507080a1d6b28c7ce037b30381ca208 |

Un hachage ne peut pas être reconverti en clé. Si vous savez comment le MDM le produit, produisez le même hachage à partir de vos propres lignes et appariez dessus. Ajoutez d'abord une vue, `vendor_hashes`, dans le domaine `erp` :

```sql
SELECT v.country, v.vendor_no,
       md5(v.country || '|' || v.vendor_no) AS record_hash
FROM "erp"."vendors" AS v
```

Enregistrez ensuite une relation de `customer_xref_hashed.record_hash` vers `vendor_hashes.record_hash`, car Provisa ne joint des tables que le long de [relations enregistrées](admin.md#relationship-editor). La vue que vous marquez lit chaque clé dans `vendor_hashes` :

```sql
SELECT 'company' AS entity, x.master_id,
       'erp' AS source, 'vendors' AS "table",
       '["country","vendor_no"]' AS "columns",
       '["' || v.country || '",' || v.vendor_no || ']' AS "keys"
FROM "mdm"."customer_xref_hashed" AS x
JOIN "erp"."vendor_hashes" AS v ON v.record_hash = x.record_hash
WHERE x.system = 'netsuite'
```

Si vous ne savez pas comment le hachage est produit, le MDM doit fournir les clés. C'est un cas où Provisa ne peut pas aider à écrire la traduction.

#### Ce qui change {: #what-changes }

Cette requête liste chaque enregistrement source avec sa clé, raccourcie ici à huit caractères. Les clés du hub sont aléatoires : celles montrées ci-dessous sont des exemples et les vôtres seront différentes :

```sql
SELECT l.source_ref, l.raw_value AS name, l.rung,
       substring(l.hub_key, 1, 8) AS hub_key, h.display_name
FROM (
  SELECT * FROM "crm"."crm_entity_links"
  UNION ALL
  SELECT * FROM "erp"."erp_entity_links"
) AS l
JOIN "entities"."company" AS h ON h.hub_key = l.hub_key
WHERE l.entity = 'company' AND l.match IN ('exact', 'name')
ORDER BY l.source_ref, l.raw_value
```

Avant que la vue soit marquée, les deux enregistrements Acme ont chacun une ligne du hub :

| source_ref | name | rung | hub_key | display_name |
| --- | --- | --- | --- | --- |
| accounts.name | Acme Corp | unresolved | 0a5fee2c | Acme Corp |
| accounts.name | Globex | name | ec010da3 | Globex |
| vendors.name | ACME Holdings | unresolved | 4de7ab9c | ACME Holdings |
| vendors.name | Globex Inc. | name | ec010da3 | Globex |

Après, ils en partagent une :

| source_ref | name | rung | hub_key | display_name |
| --- | --- | --- | --- | --- |
| accounts.name | Acme Corp | locator | 0a5fee2c | Acme Corp |
| accounts.name | Globex | name | ec010da3 | Globex |
| vendors.name | ACME Holdings | locator | 0a5fee2c | Acme Corp |
| vendors.name | Globex Inc. | name | ec010da3 | Globex |

Deux lignes du hub n'en font plus qu'une. La ligne de `acme holdings` est toujours dans le hub, marquée `retired`, et la vue du golden record l'écarte. Salesforce est la source canonique, si bien que l'enregistrement s'appelle Acme Corp.

Ce qui n'a pas changé compte tout autant :

- `accounts` et `vendors` contiennent ce qu'elles contenaient avant.
- Le modèle a les mêmes types de table. Le domaine `mdm` reçoit une table de liens comme tout domaine qui alimente une entité, et elle reste vide, car une ligne de crosswalk est une preuve concernant d'autres enregistrements.
- `M-1` n'est pas le `hub_key`. Il dit seulement quels enregistrements vont ensemble.
- Globex n'est pas dans le crosswalk et correspond toujours par le nom.

### Utiliser les noms du MDM {: #use-the-mdms-names }

La table maître du MDM contient les noms que ses intendants ont choisis. Pour les mettre sur vos golden records, faites aussi de la table maître une source de l'entité :

1. Ancrez sa colonne de nom dans l'entité, et classez-la première parmi les [sources canoniques](ontology.md#closed-entities-and-canonical-sources).
2. Ajoutez à la table de crosswalk MDM canonique une ligne pour chaque enregistrement maître, avec le MDM comme `source`, la table maître comme `table` et l'id maître à la fois comme `master_id` et comme clé.

L'enregistrement maître est alors rattaché au même enregistrement du hub que les enregistrements qu'il représente, et leur donne son nom. Ses [colonnes d'alias](ontology.md#alias-columns) fonctionnent comme sur toute autre source.

## Rechercher et vérifier un enregistrement {: #find-and-check-a-record }

Ouvrez **Contexte**, puis **Entités**, et choisissez une entité. Son panneau s'ouvre sur **Enregistrements**, qui compte les enregistrements de l'entité et les lignes sources qui les sous-tendent. Un intendant voit aussi combien d'alias attendent une revue. **Rechercher un enregistrement** cherche par nom, alias ou identifiant.

La vue d'un enregistrement se lit de haut en bas :

- **Golden record** montre chaque valeur conservée, la colonne d'où elle vient et la règle qui l'a conservée.
- **Enregistrements sources** montre chaque ligne qui lui est appariée, avec son système, sa table et sa clé, et la preuve qui l'a appariée. Un appariement par la table de crosswalk MDM canonique montre l'id maître et les clés.
- **Traçabilité** dessine le chemin de ces lignes, à travers le hub, jusqu'à chaque vue de golden record.
- **Enregistrements liés** dessine les enregistrements d'autres entités auxquels il est relié.

Vous ne voyez que les lignes et colonnes que votre rôle peut lire. Chaque enregistrement a sa propre adresse, si bien que vous pouvez envoyer à quelqu'un un lien vers lui.

### Adopter des golden records {: #adopt-golden-records }

Le hub appartient au domaine Entités. Pour produire des rapports sur ses enregistrements, un domaine les adopte avec **Adopter comme golden records**, et Provisa construit une vue matérialisée qui appartient au domaine. Il relie aussi la vue aux tables sources et au hub de l'entité, dans les deux sens, et la page de l'entité nomme ces relations. Elles disparaissent quand la vue est supprimée ou n'est plus matérialisée. Les colonnes de la vue et les droits nécessaires se trouvent sous [Golden records](ontology.md#golden-records).

### La carte des entités {: #the-entity-map }

**Afficher l'ERD**, sur la page Entités, dessine vos entités et les relations qui les relient. Chaque entité est une boîte pour les tables qui l'alimentent, et le bouton de la boîte la déploie vers elles. Une table qui ne fait que référencer une entité, comme une commande contenant la clé d'un client, reste hors de la boîte, dessinée en contour et reliée par une ligne pointillée. Choisissez une entité pour ouvrir ses enregistrements et ses sources à côté du diagramme. Voir [Carte des entités](ontology.md#entity-map).

### Outils d'entité pour les clients IA {: #entity-tools-for-ai-clients }

Les clients IA atteignent les entités par le [serveur MCP](integrations.md#mcp-ai-agents), sous le propre rôle de l'appelant.

| Outil | Ce qu'il fait |
| --- | --- |
| `list_entities` | Liste les entités, avec leurs sources et leurs règles |
| `describe_entity` | Donne la définition, les sources, les alias et les exclusions d'une entité |
| `resolve_entity` | Trouve les clés du hub vers lesquelles se résout un nom ou un identifiant, avec scores et raisons |
| `entity_references` | Liste chaque valeur source et chaque mention textuelle derrière une clé du hub |
| `entity_neighbors` | Parcourt les enregistrements reliés, avec une confiance pour chacun |
| `request_entity_exclusion` | Demande aux intendants de l'entité d'exclure un lien ou un enregistrement |
| `request_entity_grounding` | Demande aux intendants d'une colonne d'en faire une source de l'entité |

Un client IA ne peut pas modifier une entité. Les deux derniers outils émettent des demandes, et un intendant les tranche.
