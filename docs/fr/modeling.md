<!-- markdownlint-disable MD046 -->
<!-- MD046 off: mkdocs-material `===` content-tab bodies are indented, which the linter
     misreads as indented code blocks; the fenced code blocks below are required for rendering. -->

# Modélisation des données (Entities et Facts) {: #data-modeling-entities-facts }

Provisa vous donne deux primitives déclaratives, `entity` et `fact`, qui couvrent les briques dont tout schéma en étoile et tout Data Vault sont faits. Déclarez la spécification, et Provisa la traduit exactement en définitions de vues matérialisées, bitemporelles et de relations que vous écririez sinon à la main.

## Ce que sont les entities et les facts {: #what-entities-and-facts-are }

Une **entity** est une projection à clé, dédupliquée et éventuellement historisée d'une relation
source. Vous lui donnez un nom, la pointez vers une source, déclarez la clé de l'entity et les
attributs à conserver, puis choisissez un mode d'historique. Provisa écrit le SQL de la vue et
enregistre la MV. Lorsque l'historique est activé, la MV est bitemporelle.
Elle déclare alors la clé de l'entity comme `business_key` avec les colonnes de temps de validité et de temps d'enregistrement que vous indiquez.

Un **fait** est une jointure vers des clés d'entité, réduite à un grain déclaré, avec des mesures agrégées. Provisa écrit une requête de MV d'agrégat (`GROUP BY` grain + colonnes FK) et enregistre une relation pour chaque lien de dimension déclaré. Un fait sans mesure est un pur ensemble de clés, le motif link de Data Vault.

Les deux constructions sont de l'IR. Les définitions générées passent d'un moteur à l'autre sans remodélisation, qu'elles soient matérialisées dans Oracle ou Databricks ou laissées virtuelles sur un moteur MPP.

## Modes d'historique {: #history-modes }

Trois modes sont disponibles sur une entity :

| Mode | Signification |
| --- | --- |
| `none` | État courant uniquement. Pas d'historique. |
| `scd2` | Suit chaque changement, avec pour clé la clé de l'entity. |
| `snapshot` | Suit chaque rafraîchissement, avec pour clé la clé de l'entity. |

`scd2` et `snapshot` conservent tous deux chaque version, et Provisa choisit comment les stocker. Chacun demande une colonne de temps de validité et une colonne de temps d'enregistrement (`validTime`, `recordedTime`) : la date que votre activité donne à l'enregistrement, et le moment où cette version a été saisie ou modifiée. [Vues avec historique](configuration.md#views-with-history-time-travel) explique les deux temps.

Les faits n'ont pas de mode d'historique propre ; leur couverture dans le temps vient de l'historique des entités sous-jacentes.

## Mesures et agrégations {: #measures-and-aggregations }

Les mesures sont déclarées sous forme de paires `column:agg`. Agrégations prises en charge
 :

`sum` &nbsp;`avg` &nbsp;`min` &nbsp;`max` &nbsp;`count`

L'agrégation par défaut est `sum`.

## Exemple pratique : entity Customer + fact Sales {: #worked-example-customer-entity-sales-fact }

### Les tables source {: #the-source-tables }

- `raw.customers` : id, name, region, tier, effective_date, updated_at
- `raw.orders` : order_id, customer_id, amount, quantity

### Enregistrer l'entity Customer {: #register-the-customer-entity }

=== "Admin UI"

    1. Ouvrez **Tables** et cliquez sur **+ Model**.
    2. Choisissez **Entity (dimension)**.
    3. Remplissez le formulaire :
       - **Name :** `Customer`
       - **Source relation :** `raw.customers`
       - **Domain :** *(votre domaine)*
       - **Business key :** `id`
       - **Attributes :** `name, region, tier`
       - **Keep history :** `Bitemporal`
       - **Valid time :** `effective_date`
       - **Recorded time :** `updated_at`
    4. Cliquez sur **Create**.

=== "GraphQL API"

    ```graphql
    mutation {
      registerEntity(input: {
        name: "Customer"
        source: "raw.customers"
        domainId: "sales"
        key: ["id"]
        attributes: ["name", "region", "tier"]
        history: "scd2"
        validTime: "effective_date"
        recordedTime: "updated_at"
      }) {
        success
        message
      }
    }
    ```

Provisa génère et enregistre cette MV bitemporelle :

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- registered as a bitemporal MV: business_key ["id"], valid_time effective_date,
-- recorded_time updated_at
```

### Enregistrer le fact Sales {: #register-the-sales-fact }

=== "Admin UI"

    1. Cliquez à nouveau sur **+ Model**.
    2. Choisissez **Fact**.
    3. Remplissez le formulaire :
       - **Name :** `Sales`
       - **Source relation :** `raw.orders`
       - **Domain :** *(votre domaine)*
       - **Grain :** `order_id`
       - **Measures :** `amount:sum, quantity:sum`
       - **Dimensions :** `Customer:customer_id`
    4. Cliquez sur **Create**.

=== "GraphQL API"

    ```graphql
    mutation {
      registerFact(input: {
        name: "Sales"
        source: "raw.orders"
        domainId: "sales"
        grain: ["order_id"]
        measures: [
          { column: "amount", agg: "sum" }
          { column: "quantity", agg: "sum" }
        ]
        dimensions: [
          { entity: "Customer", via: "customer_id" }
        ]
      }) {
        success
        message
      }
    }
    ```

Provisa génère et enregistre :

```sql
SELECT "order_id", "customer_id",
       SUM("amount") AS "amount",
       SUM("quantity") AS "quantity"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id"
```

Plus une relation enregistrée : `Sales.customer_id → Customer` (cardinalité : many-to-one).

## Le formulaire Model (interface d'administration) {: #the-model-form-admin-ui }

Le bouton **+ Model** apparaît sur la page **Tables** (infobulle : "Model an entity or fact
(star schema / Data Vault)"). Cliquez dessus pour ouvrir le formulaire entity/fact. La flèche à côté
ouvre un menu de trois choix :

| Élément de menu | Ouvre |
| --- | --- |
| **Entity/Fact** | Le formulaire entity/fact, comme un clic sur **+ Model** |
| **Star Schema** | L'[assistant Star Schema](#the-modeling-wizards) |
| **Data Vault** | L'[assistant Data Vault](#the-modeling-wizards) |

Chacun s'ouvre dans le panneau de détail à côté de la liste des tables.

Un contrôle segmenté en haut du formulaire entity/fact bascule entre **Entity (dimension)** et
**Fact**.

### Champs Entity {: #entity-fields }

| Champ | Obligatoire | Remarques |
| --- | --- | --- |
| Name | oui | Le nom de la MV dans le catalogue |
| Source relation | oui | Relation en notation pointée, p. ex. `raw.customers` |
| Domain | oui | Domaine auquel appartient la MV |
| Entity key | oui | Colonne(s) clé séparée(s) par des virgules, p. ex. `id` |
| Attributes | non | Colonnes d'attributs séparées par des virgules, p. ex. `name, region, tier` |
| Keep history (Time Travel) | non | `Off` ou `Bitemporal` ; la valeur par défaut est `Off` |
| Valid time | avec historique | La colonne contenant la date que votre activité donne à l'enregistrement |
| Recorded time | avec historique | La colonne contenant le moment où cette version a été saisie ou modifiée |

### Champs Fact {: #fact-fields }

| Champ | Obligatoire | Remarques |
| --- | --- | --- |
| Name | oui | Le nom de la MV dans le catalogue |
| Source relation | oui | Relation en notation pointée, p. ex. `raw.orders` |
| Domain | oui | Domaine auquel appartient la MV |
| Grain | oui | Colonne(s) de grain séparée(s) par des virgules, p. ex. `order_id` |
| Measures | non | Paires `col:agg` séparées par des virgules, p. ex. `amount:sum, quantity:sum` |
| Dimensions | non | Paires `Entity:fk_column` séparées par des virgules, p. ex. `Customer:customer_id` |

Lorsque `agg` est omis dans une mesure (`amount` au lieu de `amount:sum`), la valeur par défaut
est `sum`.

## Les assistants de modélisation {: #the-modeling-wizards }

Si vous pensez en star schemas ou en Data Vault, vous n'avez pas à traduire vous-même votre
conception en entities et en facts. Les éléments **Star Schema** et **Data Vault** du menu **+ Model**
ouvrent chacun un assistant qui pose ses questions dans les termes de la méthode. Il crée ensuite les
entities, les facts et les relationships que les réponses appellent. Les assistants créent les tables par
le même abaissement `registerEntity` et `registerFact` que le formulaire : ce qu'ils produisent
est donc constitué d'entities et de facts ordinaires.

Une étape incomplète indique ce qu'il lui manque. Choisissez le domaine à la première étape.
Chaque table que l'assistant crée y est enregistrée.

### Assistant Star Schema {: #star-schema-wizard }

| Étape | Ce qu'elle demande |
| --- | --- |
| Processus métier | Le processus que le fait enregistre (il nomme la table de faits), la table enregistrée où ses événements sont consignés, et le type de fait : transaction, instantané périodique ou instantané cumulatif |
| Grain | Ce que représente une ligne du fait, en mots et sous la forme de la ou des colonnes qui l'identifient |
| Dimensions | Pour chaque dimension : son nom, la colonne du fait qui la désigne, et soit une dimension existante à partager (une dimension conforme), soit sa propre table, sa clé et ses attributs. Comment elle gère le changement : type 1 (écrasement), type 2 (conserver chaque version) ou instantané. Le type 2 et l'instantané demandent une colonne de temps de validité et une colonne de temps d'enregistrement |
| Mesures | Les colonnes numériques, chacune avec son agrégation et son caractère additif, semi-additif ou non additif |

Chaque nouvelle dimension devient une entity clé sur sa clé métier, avec un historique `scd2` ou
`snapshot` pour le type 2 ou l'instantané. Le fait devient un fact au grain déclaré, avec un lien
de dimension vers chaque dimension.

### Assistant Data Vault {: #data-vault-wizard }

| Étape | Ce qu'elle demande |
| --- | --- |
| Hubs et clés métier | Pour chaque concept métier central : son nom, la source d'enregistrement d'où il est chargé, sa clé métier, et une table same-as facultative appariant une clé maître à un doublon |
| Links | Pour chaque unité de travail : la table link, les deux hubs ou plus qu'elle relie avec la colonne clé de chaque hub, et si la relation peut prendre fin |
| Satellites | Pour chaque satellite : le hub ou le link qu'il décrit, sa table, la ou les colonnes portant la clé de ce hub ou de ce link, ses attributs, pourquoi ils sont groupés (source, rythme de changement ou sensibilité), et une clé multi-active facultative. La profondeur d'historique (chaque version, ou valeurs courantes seulement) s'applique à tous les satellites |
| Business vault | Règles facultatives qui dérivent des valeurs du raw vault, comme `lifetime value = sum of order totals` |

Ce que devient chaque réponse :

| Artefact Data Vault | Créé comme |
| --- | --- |
| Hub | Une entity clé sur la clé métier, sans historique |
| Link same-as | Un fact sans mesure, qui relie le hub à lui-même |
| Link | Un fact sans mesure dont le grain est constitué des clés participantes, relié à chaque hub |
| Satellite d'effectivité (un link qui peut prendre fin) | Une entity clé sur les clés du link, avec temps de validité et d'enregistrement, reliée à son link |
| Satellite | Une entity clé sur la clé métier de son hub (plus sa clé multi-active, le cas échéant), reliée à son hub |
| Satellite de link | Une entity clé sur les clés du link, reliée à son link |
| Règle du business vault | Non créée. Elle est écrite dans la description de la table dont elle dérive, pour que vous la construisiez comme une vue |

Chaque satellite et chaque satellite d'effectivité est relié à son hub ou à son link en plusieurs-à-un, de sorte
qu'une requête peut passer d'un hub à son historique descriptif. Avec **Every version** choisi, les satellites conservent
un historique `scd2` et demandent des colonnes de temps de validité et de temps d'enregistrement.

### Vérifier et créer {: #review-and-create }

Avant toute création, la dernière étape montre ce que devient chaque réponse dans Provisa. Chaque table est
listée comme une entity ou un fact avec sa clé ou son grain, son historique, ses mesures, ses relationships et une
description provisoire. Son nom est prérempli selon la convention de la méthode, et vous pouvez le modifier à cet endroit.

| Méthode | Préfixes |
| --- | --- |
| Star schema | `dim_`, `fact_` |
| Data Vault | `hub_`, `lnk_`, `sat_` |

Par exemple, un hub pour le concept « Customer » est proposé sous le nom `hub_customer`, et un satellite
d'effectivité d'un link « places order » sous le nom `sat_places_order_effectivity`. Effacez le préfixe si
les personnes qui interrogent les tables ne doivent pas le voir.

**Create** enregistre d'abord les entities, puis les facts, puis les relationships. Le premier refus
l'arrête. Les tables déjà créées le restent, et le résultat liste chaque table comme créée, refusée
(avec la raison) ou non créée.

L'assistant ne fait que créer. Il ne modifie ni ne régénère jamais ce qu'il a produit. Modifiez ces tables dans
**Registered Tables** ou dans le formulaire entity/fact, et révisez-y leurs descriptions provisoires.

## L'API GraphQL {: #the-graphql-api }

Les deux mutations résident dans le schéma d'administration.

### `registerEntity`

```graphql
mutation RegisterEntity($input: EntityInput!) {
  registerEntity(input: $input) {
    success
    message
  }
}
```

Champs de `EntityInput` :

| Champ | Type | Par défaut | Description |
| --- | --- | --- | --- |
| `name` | String | — | Nom de catalogue pour la MV de l'entity |
| `source` | String | — | Relation source (`schema.table` ou entre guillemets) |
| `domainId` | String | — | Id du domaine |
| `key` | [String] | — | Colonne(s) clé de l'entity |
| `attributes` | [String] | `[]` | Colonnes d'attributs à projeter |
| `history` | String | `"none"` | `"none"` \| `"scd2"` \| `"snapshot"` |
| `validTime` | String | `null` | Colonne du temps de validité ; obligatoire quand `history` ne vaut pas `"none"` |
| `recordedTime` | String | `null` | Colonne du temps d'enregistrement ; obligatoire quand `history` ne vaut pas `"none"` |
| `visibleTo` | [String] | `["public"]` | Liste de visibilité par rôle |
| `description` | String | `null` | Description de la table enregistrée |

### `registerFact`

```graphql
mutation RegisterFact($input: FactInput!) {
  registerFact(input: $input) {
    success
    message
  }
}
```

Champs de `FactInput` :

| Champ | Type | Par défaut | Description |
| --- | --- | --- | --- |
| `name` | String | — | Nom de catalogue pour la MV du fact |
| `source` | String | — | Relation source |
| `domainId` | String | — | Id du domaine |
| `grain` | [String] | — | Colonne(s) de grain pour le GROUP BY |
| `measures` | [MeasureInput] | `[]` | Paires `{ column, agg }` |
| `dimensions` | [DimRefInput] | `[]` | Paires `{ entity, via }` |
| `visibleTo` | [String] | `["public"]` | Liste de visibilité par rôle |
| `description` | String | `null` | Description de la table enregistrée |

`MeasureInput` : `{ column: String, agg: String }` ; agg vaut `"sum"` par défaut.

`DimRefInput` : `{ entity: String, via: String }` ; `entity` est le nom de l'entity référencée ; `via` est la colonne FK sur la source du fact.

En cas de succès, `registerFact` renvoie un message de la forme :
`Fact 'Sales' registered with 1 dimension link(s)`.

## Star schema de Kimball et Data Vault {: #kimball-star-schema-and-data-vault }

Aucun des deux modèles ne nécessite d'outillage distinct. Les deux mêmes primitives se
composent pour former l'un comme l'autre.

Les [assistants de modélisation](#the-modeling-wizards) construisent l'un ou l'autre à partir de questions posées dans les termes de la méthode. Les parcours ci-dessous montrent les primitives sous-jacentes, écrites à la main.

### Star schema de Kimball {: #kimball-star-schema }

Ce parcours construit une étoile à trois dimensions. Deux tables source sont nouvelles :

- `raw.products` : `product_id`, `name`, `category`, `list_price`
- `raw.date_spine` : `date_key`, `year`, `quarter`, `month`

`raw.orders` gagne ici aussi les colonnes `product_id` et `order_date`.

#### Choisir le type de SCD {: #choosing-scd-type }

Le mode d'historique est le seul paramètre qui distingue SCD Type 1 de Type 2 :

| Type SCD | Mode d'historique | Effet |
| --- | --- | --- |
| Type 1 (état courant uniquement) | `none` | La MV est reconstruite à chaque rafraîchissement ; aucun historique de lignes |
| Type 2 (versionné) | `scd2` | MV bitemporelle ; chaque changement ajoute une nouvelle version, avec pour clé la clé de l'entity |

Utilisez `scd2` quand les requêtes en aval doivent joindre une dimension telle qu'elle était au moment de la transaction, comme le niveau d'un client au moment de l'achat plutôt que son niveau actuel. Utilisez `none` pour des tables de référence stables. Un axe de dates ne change jamais, et un catalogue de produits dont seul le prix actuel compte peut être reconstruit à chaque rafraîchissement.

#### Décision du grain {: #grain-decision }

Le grain est le niveau de détail le plus fin auquel répond le fait. `order_id` donne une ligne par commande et garde la possibilité de compter les commandes distinctes et de joindre n'importe quelle dimension au niveau de la commande. Un grain plus grossier, par exemple `["customer_id", "order_date"]`, pré-agrège entre commandes et perd ce détail définitivement. Déclarez le grain le plus fin dont le métier a besoin ; les agrégats plus grossiers se dérivent facilement ensuite.

#### Enregistrer les dimensions {: #register-the-dimensions }

**Customer** (SCD Type 2 — les changements de tier doivent être conservés) :

```graphql
mutation {
  registerEntity(input: {
    name: "Customer"
    source: "raw.customers"
    domainId: "sales"
    key: ["id"]
    attributes: ["name", "region", "tier"]
    history: "scd2"
    validTime: "effective_date"
    recordedTime: "updated_at"
  }) { success message }
}
```

Génère une MV bitemporelle avec pour clé `id` :

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- bitemporal MV: business_key ["id"], valid_time effective_date, recorded_time updated_at
```

**Product** (SCD Type 1 — catalogue courant, aucun historique de versions nécessaire) :

```graphql
mutation {
  registerEntity(input: {
    name: "Product"
    source: "raw.products"
    domainId: "sales"
    key: ["product_id"]
    attributes: ["name", "category", "list_price"]
    history: "none"
  }) { success message }
}
```

Génère une MV ordinaire reconstruite à chaque rafraîchissement :

```sql
SELECT "product_id", "name", "category", "list_price" FROM "raw"."products"
```

**DateDim** (aucun historique — une date est immuable) :

```graphql
mutation {
  registerEntity(input: {
    name: "DateDim"
    source: "raw.date_spine"
    domainId: "sales"
    key: ["date_key"]
    attributes: ["year", "quarter", "month"]
    history: "none"
  }) { success message }
}
```

Génère :

```sql
SELECT "date_key", "year", "quarter", "month" FROM "raw"."date_spine"
```

#### Enregistrer le fact Sales sur trois dimensions {: #register-the-sales-fact-across-three-dimensions }

Grain : `order_id`. Trois références de dimension, avec une colonne FK chacune. Les deux mesures sont des sommes additives.

```graphql
mutation {
  registerFact(input: {
    name: "Sales"
    source: "raw.orders"
    domainId: "sales"
    grain: ["order_id"]
    measures: [
      { column: "amount",   agg: "sum" }
      { column: "quantity", agg: "sum" }
    ]
    dimensions: [
      { entity: "Customer", via: "customer_id" }
      { entity: "Product",  via: "product_id"  }
      { entity: "DateDim",  via: "order_date"  }
    ]
  }) { success message }
}
```

Provisa calcule `group_cols = dedup([grain] + [dim FKs])`
= `["order_id", "customer_id", "product_id", "order_date"]` et génère
 :

```sql
SELECT "order_id", "customer_id", "product_id", "order_date",
       SUM("amount")   AS "amount",
       SUM("quantity") AS "quantity"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id", "product_id", "order_date"
```

Trois relations sont enregistrées automatiquement :

| Relation | Cardinalité |
| --- | --- |
| `Sales.customer_id → Customer` | many-to-one |
| `Sales.product_id → Product` | many-to-one |
| `Sales.order_date → DateDim` | many-to-one |

#### Dimensions conformes {: #conformed-dimensions }

Une dimension conforme est enregistrée une seule fois et référencée par nom depuis un nombre
quelconque de facts. Supposons que `raw.returns` contienne `return_id`, `customer_id`,
`product_id` et `amount`. Le fact Returns réutilise Customer et Product sans les réenregistrer :

```graphql
mutation {
  registerFact(input: {
    name: "Returns"
    source: "raw.returns"
    domainId: "sales"
    grain: ["return_id"]
    measures: [{ column: "amount", agg: "sum" }]
    dimensions: [
      { entity: "Customer", via: "customer_id" }
      { entity: "Product",  via: "product_id"  }
    ]
  }) { success message }
}
```

`Sales` et `Returns` pointent tous deux vers les mêmes entities `Customer` et `Product`. Les
chemins de jointure de Provisa garantissent que les requêtes passant par l'un ou l'autre fact
traversent la même définition de dimension.

---

### Data Vault

Les mêmes primitives se mappent directement sur le vocabulaire Data Vault :

| Artefact DV | Primitive | Historique |
| --- | --- | --- |
| Hub | `entity` | `none` — clés d'entity uniquement |
| Satellite | `entity` | `scd2` ou `snapshot` — historique des attributs aux côtés de la clé du hub |
| Link | `fact` sans mesure | — |
| Bridge / link agrégé | `fact` avec mesures | — |

L'exemple construit un vault minimal sur `raw.customers` et `raw.orders`.

#### Hubs

Un hub ne contient que la clé de l'entity, rien d'autre. `attributes: []` avec
`history: "none"` produit un ensemble de clés courantes dédupliqué ; l'historique des attributs
vit entièrement dans le satellite.

```graphql
mutation {
  registerEntity(input: {
    name: "CustomerHub"
    source: "raw.customers"
    domainId: "vault"
    key: ["id"]
    attributes: []
    history: "none"
  }) { success message }
}
```

Génère :

```sql
SELECT "id" FROM "raw"."customers"
```

```graphql
mutation {
  registerEntity(input: {
    name: "OrderHub"
    source: "raw.orders"
    domainId: "vault"
    key: ["order_id"]
    attributes: []
    history: "none"
  }) { success message }
}
```

Génère :

```sql
SELECT "order_id" FROM "raw"."orders"
```

#### Satellite

Le satellite se place aux côtés de la clé du hub et porte l'historique complet des attributs. Utilisez `scd2` pour suivre chaque changement, ou `snapshot` pour suivre chaque rafraîchissement.

```graphql
mutation {
  registerEntity(input: {
    name: "CustomerSat"
    source: "raw.customers"
    domainId: "vault"
    key: ["id"]
    attributes: ["name", "region", "tier"]
    history: "scd2"
    validTime: "effective_date"
    recordedTime: "updated_at"
  }) { success message }
}
```

Génère :

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- bitemporal MV: business_key ["id"], valid_time effective_date, recorded_time updated_at
```

`CustomerSat` et `CustomerHub` ont tous deux pour clé `id`. Le hub est la cible de jointure
stable ; le satellite fournit un accès aux attributs à un instant donné via la couche
bitemporelle.

#### Link (fact sans mesure) {: #link-measureless-fact }

Un link enregistre quelles clés de hub sont apparues ensemble. Il ne contient que des clés, sans mesure, et Provisa omet le `GROUP BY` quand `measures` est vide.

```graphql
mutation {
  registerFact(input: {
    name: "OrderCustomerLink"
    source: "raw.orders"
    domainId: "vault"
    grain: ["order_id"]
    measures: []
    dimensions: [
      { entity: "CustomerHub", via: "customer_id" }
      { entity: "OrderHub",    via: "order_id"    }
    ]
  }) { success message }
}
```

`group_cols = dedup(["order_id"] + ["customer_id", "order_id"])` = `["order_id", "customer_id"]`.
Aucune mesure, donc pas de `GROUP BY`. Génère :

```sql
SELECT "order_id", "customer_id" FROM "raw"."orders"
```

Deux relations sont enregistrées : `OrderCustomerLink.customer_id → CustomerHub` et
`OrderCustomerLink.order_id → OrderHub`, toutes deux many-to-one
.

#### Bridge / link agrégé {: #bridge-aggregate-link }

Ajoutez des mesures au link et Provisa émet le `GROUP BY`, produisant un bridge préagrégé. Au
grain `order_id`, avec un client par commande, le résultat est une ligne agrégée par commande :

```graphql
mutation {
  registerFact(input: {
    name: "OrderSummary"
    source: "raw.orders"
    domainId: "vault"
    grain: ["order_id"]
    measures: [{ column: "amount", agg: "sum" }]
    dimensions: [
      { entity: "CustomerHub", via: "customer_id" }
      { entity: "OrderHub",    via: "order_id"    }
    ]
  }) { success message }
}
```

`group_cols = dedup(["order_id"] + ["customer_id", "order_id"])` = `["order_id", "customer_id"]`
(le `order_id` dupliqué de la liste de dimensions est supprimé par `_dedup`).
Génère :

```sql
SELECT "order_id", "customer_id", SUM("amount") AS "amount"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id"
```

Le modèle ne décide pas de la méthodologie. Le grain, la conformité, le choix du SCD et la
répartition hub/satellite restent des décisions du modélisateur. Provisa les exécute.

## Colonnes calculées {: #computed-columns }

Une **colonne calculée** est une valeur obtenue à partir des autres colonnes de la même ligne, comme un nom complet ou un montant net. Vous l'écrivez une fois sur la table, et chaque requête qui la lit reçoit la même définition.

Ouvrez la table sur la page Tables, modifiez-la, et choisissez **Computed column** dans sa section Columns. Donnez à la colonne un nom et une expression, puis enregistrez la table. Dans un fichier de configuration, listez-la sous la table :

```yaml
tables:
  - source_id: sales-pg
    domain_id: sales
    schema: public
    table: orders
    columns:
      - name: amount
      - name: discount
    computed_columns:
      - name: net_amount
        expression: "amount - coalesce(discount, 0)"
      - name: is_large
        expression: "net_amount > 10000"
```

L'expression est du SQL PostgreSQL, quelle que soit la base de données qui contient la table. Elle peut utiliser une autre colonne calculée, comme le fait ici `is_large`. Les agrégats, les fonctions de fenêtrage, les sous-requêtes et les colonnes d'autres tables sont refusés à l'enregistrement, tout comme deux colonnes qui dépendent l'une de l'autre. Un agrégat sur de nombreuses lignes a sa place dans une [métrique](#metrics).

Vous lisez une colonne calculée en SQL par son nom, comme n'importe quelle colonne stockée : dans la liste du select, un filtre, une jointure, un regroupement ou un tri. Elle est en lecture seule.

```sql
SELECT is_large, sum(net_amount)
FROM sales.orders
GROUP BY is_large;
```

La valeur est calculée à partir de ce que votre rôle peut lire. Si une colonne qu'elle utilise est masquée pour vous, l'expression voit la valeur masquée. Si cette colonne vous est cachée, la colonne calculée l'est aussi. Une règle peut également masquer ou cacher la colonne calculée elle-même.

Provisa envoie l'expression à la source quand la source peut l'évaluer exactement. Sinon, le moteur la calcule à partir des colonnes qu'il lit. `EXPLAIN` dit lequel des deux s'est produit pour chaque colonne calculée. Dans la [traçabilité](lineage.md), la colonne calculée apparaît comme une étape à part entre les colonnes stockées et ce qui la lit, avec son expression sur la ligne.

## Métriques {: #metrics }

Une **métrique** est une définition d'agrégat nommée et gouvernée, sans grain propre. Le grain, c'est-à-dire les dimensions selon lesquelles l'agrégat est ventilé, est fixé par l'appelant au moment de la requête et non à la définition. C'est ce qui distingue une métrique d'une vue : une vue fige le grain à sa création, une métrique reste ouverte jusqu'à ce qu'on l'interroge.

### L'objet Metric {: #the-metric-object }

| Champ | Obligatoire | Remarques |
| --- | --- | --- |
| `name` | oui | snake_case, p. ex. `net_revenue`. Validé : `[a-z][a-z0-9_]*` |
| `expression` | oui | ANSI-SQL agrégatif ; doit inclure au moins une fonction d'agrégation |
| `datatype` | non | Indication du type de résultat, p. ex. `number`, `integer` |
| `description` | non | Définition métier lisible par un humain |
| `ai_context` | non | Texte destiné aux consommateurs IA — projeté vers les outils MCP, pg_description, la documentation GraphQL et l'export Ossie |
| `visible_to` | non | Liste de rôles ; la valeur par défaut est `["*"]` (tous les rôles) |
| `public` | non | `true` liste la métrique dans tous les domaines au lieu des seuls domaines auxquels appartiennent ses tables. Il n'accorde rien : `visible_to` décide toujours qui la lit. Vaut `false` par défaut |
| `from_fact` | — | Défini automatiquement lorsque la métrique a été générée à partir d'une mesure de fact |

Les références de colonnes dans l'expression doivent être qualifiées par leur table (`orders.amount`). Une colonne non qualifiée est une erreur bloquante à l'expansion de la métrique, et rien ne la laisse passer avec un simple avertissement.

Le référentiel de métriques valide l'expression à chaque écriture. Une expression qui ne
s'analyse pas correctement ou qui ne contient aucune fonction d'agrégation est rejetée ; elle
n'est jamais stockée.

Exemple d'entrée de configuration :

```yaml
metrics:
  - name: net_revenue
    expression: "SUM(orders.amount) - SUM(orders.refunds)"
    datatype: number
    description: "Order revenue after refunds"
    ai_context: "Net revenue: total order amounts minus approved refunds. Use for P&L."
```

### Interroger une métrique {: #querying-a-metric }

Le compilateur réserve le schéma `metrics`, et chaque métrique y est adressable comme relation virtuelle. Interrogez-la comme une table : les colonnes sélectionnées deviennent l'ensemble de dimensions et le GROUP BY :

```sql
-- Scalar total (no dimension)
SELECT value FROM metrics.net_revenue;

-- Broken out by region and month
SELECT region, month, value FROM metrics.net_revenue GROUP BY region, month;
```

Le compilateur réécrit ceci en un véritable agrégat groupé sur les tables sémantiques
sous-jacentes avant l'exécution de la gouvernance, de sorte que la RLS et le masquage
s'appliquent aux colonnes réelles.

`SELECT *` sur une relation de métrique est refusé. Nommez explicitement les colonnes de dimension et `value`.

Lorsque l'expression d'une métrique s'étend sur plusieurs tables, le compilateur les joint via
les relations enregistrées. Une dimension qui est une colonne d'une table directement
référencée se résout vers cette table. Une dimension à un saut de relation est jointe
automatiquement. Deux sauts, ou une dimension ambiguë, constituent une erreur bloquante qui
nomme le responsable.

### Métriques issues des spécifications de fact {: #metrics-from-fact-specs }

Lors de l'enregistrement d'un fact, chaque mesure déclarée enregistre automatiquement un objet
Metric correspondant. Le champ `from_fact` de la métrique enregistre le nom de la table de
fact source, et les dimensions de regroupement valides sont les attributs d'entity accessibles
via les relations FK du fact.

Les métriques enregistrées automatiquement apparaissent sur la page Metrics avec un badge
**fact**. Elles peuvent être modifiées comme n'importe quelle autre métrique.

### Vues composées de métriques (view_metrics) {: #metric-composed-views-view_metrics }

Une vue `view_metrics` fixe le grain d'une métrique au moment de la définition. Déclarez les
noms des métriques, les colonnes de dimension et les filtres optionnels ; le compilateur
génère le SELECT.

```yaml
tables:
  - source_id: pg1
    domain_id: sales
    schema: public
    table: monthly_revenue
    view_metrics:
      metrics: [net_revenue]
      dimensions: [region, month]
      filters: ["orders.status = 'completed'"]
```

Le compilateur génère (pour cet exemple) :

```sql
SELECT orders.region AS region, orders.month AS month,
       SUM(orders.amount) - SUM(orders.refunds) AS net_revenue
FROM orders
WHERE orders.status = 'completed'
GROUP BY orders.region, orders.month
```

`view_metrics` et `view_sql` s'excluent mutuellement sur une même table.

**Régénération automatique lors du changement d'une métrique.** Lorsque l'expression d'une
métrique est mise à jour, chaque vue `view_metrics` qui la référence est recompilée et le
nouveau SQL est persisté immédiatement. La vue ne peut pas dériver de la définition de la
métrique, par construction.

**Appels `metric()` en ligne dans du SQL de vue écrit à la main.** Un `view_sql` écrit à la
main peut aussi référencer des métriques via `metric('name')`. Le compilateur remplace chaque
appel par l'expression de la métrique et enregistre un lien de traçabilité. Cela donne aux
vues écrites à la main la même propriété de recompilation automatique lorsqu'elles référencent
une métrique plutôt que d'en copier la formule.

Remarque : les vues du fichier de configuration qui utilisent des appels `metric()` en ligne se régénèrent au rechargement de la configuration, et un upsert de la métrique ne les régénère pas.

### La page d'administration Metrics {: #the-metrics-admin-page }

Ouvrez l'élément de navigation **Metrics** pour gérer les métriques gouvernées. Cliquez sur une
ligne pour développer un panneau de détail en lecture seule ; cliquez sur **Edit** à
l'intérieur pour passer en édition en ligne (sans fenêtre modale). **New Metric** ouvre une
carte de création en ligne au-dessus du tableau. La confirmation de suppression est la seule
fenêtre modale de la page.

Le formulaire de création/modification propose un constructeur à trois sélecteurs pour les métriques issues de facts : choisissez la table de fact source (filtrée sur `modelingRole=fact`), une colonne de mesure et une fonction d'agrégation (`SUM`, `AVG`, `COUNT`, `MIN`, `MAX`). Le datatype est dérivé automatiquement : `COUNT → bigint`, `AVG → numeric`, `SUM/MIN/MAX → the measure column's type` (le type de la colonne de mesure). Pour tout le reste, saisissez vous-même l'expression.

## Passer d'un moteur à l'autre {: #moving-between-engines }

Chaque appel d'enregistrement suit le même chemin qu'une MV écrite à la main. La spécification entity/fact est une représentation intermédiaire ; ce n'est ni un modèle ni une macro. L'entrepôt cible est une propriété du déploiement, et le modèle ne le nomme pas. Changez le moteur cible, et les mêmes déclarations `entity` / `fact` se matérialisent là-bas, car le SQL généré et l'historique bitemporel est neutre vis-à-vis du moteur par conception.
