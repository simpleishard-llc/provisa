# Resolvers de code

Logique métier en Python, Node, Go ou Rust.

Si vous avez déjà écrit un serveur GraphQL, vous connaissez ce modèle. Un resolver de code est une fonction qui répond pour un type d'objet. En GraphQL, une fonction marquée `@table` *est* le resolver du type de sa table. Provisa l'appelle avec les arguments de la requête et gouverne ce qui revient.

Ce qui change par rapport à un resolver écrit à la main :

- **Gouverné.** La visibilité, les masques et les règles de ligne s'appliquent aux lignes que renvoie votre fonction, comme pour toute table.
- **Par lots.** Une fonction `@loader` reçoit toutes les clés d'une jointure en un seul appel, le modèle DataLoader.
- **Informé de ce que demande la lecture.** Les filtres, le tri, la limite et les colonnes de la lecture atteignent votre fonction comme son contexte de lecture, qu'elle peut employer ou ignorer.
- **Servi partout.** La même fonction répond à GraphQL, SQL (sur HTTP, pgwire et Arrow Flight), Cypher (sur HTTP et Bolt), gRPC, REST, JSON:API et MCP.

Les resolvers de code sont l'une des trois façons d'écrire la logique métier dans Provisa. Voir [La logique métier dans Provisa](business-logic.md).

## Un premier resolver {: #an-example }

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Region:
        code: str
        name: str


    def regions() -> list[Region]:
        """Sales regions.

        @table
        """
        return [
            Region(code="emea", name="Europe, Middle East and Africa"),
            Region(code="amer", name="Americas"),
            Region(code="apac", name="Asia Pacific"),
        ]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Region:
        code: str
        name: str


    @table
    def regions() -> list[Region]:
        """Sales regions."""
        return [
            Region(code="emea", name="Europe, Middle East and Africa"),
            Region(code="amer", name="Americas"),
            Region(code="apac", name="Asia Pacific"),
        ]
    ```

Pour le servir :

1. Ajoutez une source `python` et pointez-la vers le code : un paquet PyPI, un commit Git, un téléversement ou un dossier (voir [D'où vient le code](#where-the-code-comes-from)).
2. Enregistrez-la. Provisa installe le code, le lit, et propose `regions` comme table avec les colonnes `code` et `name`.
3. Un steward enregistre la table dans un domaine, ici `sales`, et l'accorde comme n'importe quelle autre.

Lisez-la ensuite en GraphQL :

```graphql
{
  regions {
    code
    name
  }
}
```

Ou en SQL :

```sql
SELECT code, name
FROM sales.regions
```

Node fonctionne de la même façon, avec des balises JSDoc et des types TypeScript ; voir [Node](#node).

Chaque exemple montre d'abord la balise dans une docstring ou un JSDoc. Son onglet **SDK** montre la même fonction écrite avec le SDK facultatif de Provisa, `provisa-sdk` pour Python, `@provisa/sdk` pour TypeScript ou `provisa.dev/sdk/go` pour Go, où chaque balise est un décorateur, une enveloppe ou un enregistrement. Provisa lit les deux comme la même fonction. Le SDK ajoute une chose : votre vérificateur de types tient la fonction aux règles de sa balise pendant que vous l'écrivez, de sorte qu'une `@table` qui renvoie un seul objet ou un `@loader` sans contexte de lecture échoue dans votre éditeur plutôt que quand Provisa lit le code. Le code qui n'importe rien de Provisa continue de fonctionner, et la forme docstring reste.

## Construire {: #build }

### Ce que devient une fonction {: #what-a-function-becomes }

Provisa lit les déclarations propres à votre code : docstrings et annotations de type en Python, balises JSDoc et types TypeScript en Node.

| Balise | Devient |
|---|---|
| `@table` | Une table. La fonction renvoie une liste ou un itérable, et chaque élément est une ligne. |
| `@command` | Une commande, exécutée à la demande. |
| `@stream` | Une table en direct. La fonction est un générateur, et chaque ligne est envoyée au moment où elle est produite. |
| `@columns` | Une transformation de colonnes : un lot de lignes en entrée, un résultat par ligne en sortie. Voir [Transformations de colonnes](#column-transforms). |

- Une fonction sans balise est ignorée.
- Une balise que Provisa ne connaît pas est refusée, de même qu'un type qu'il ne peut pas faire correspondre. Le refus liste tous les problèmes à la fois, pour que vous les corrigiez en une passe.

Le type de ligne donne les colonnes :

- Le texte, les nombres, les booléens, les dates et les horodatages correspondent à leurs types de colonne. Les listes restent des listes, et les objets imbriqués deviennent des types nommés.
- En Python, un type de ligne est une dataclass, un `TypedDict`, un `NamedTuple`, un modèle Pydantic ou toute classe à champs annotés. Les lignes d'un modèle Pydantic sont envoyées comme les donne `model_dump(by_alias=True)`, donc un champ avec un alias devient une colonne nommée par son alias.
- En TypeScript, un type de ligne est une interface, un alias de type ou une classe.
- Une fonction `@table` peut aussi renvoyer ou produire de l'Arrow au lieu de lignes : un `Table`, `RecordBatch` ou `RecordBatchReader` pyarrow en Python, ou un `Table` ou `RecordBatch` apache-arrow en Node. L'Arrow est envoyé tel quel, ses colonnes appariées par nom à celles du type de ligne, et toute colonne que le type de ligne ne déclare pas est abandonnée. Python convertit chaque colonne vers son type déclaré ; en Node, chaque colonne doit déjà l'avoir.
- Une colonne décimale tient jusqu'à 29 chiffres entiers et 9 décimales. Une valeur qui en a davantage est refusée par son nom et jamais arrondie.
- La documentation propre d'un champ devient la description de sa colonne à l'enregistrement de la table : un `Field(description=...)` Pydantic, ou un commentaire de documentation sur une propriété TypeScript.
- Un type de ligne lâche (`Any` ou un `dict` en Python, `any`, `unknown` ou un `Record` en TypeScript) n'a aucune colonne à lire, donc il est refusé, en nommant la fonction. Déclarez une ligne typée dont les champs sont les colonnes. Un seul champ d'une ligne typée peut être lâche ; il devient une colonne JSON.

### Balises sur une table {: #table-tags }

Une ligne `@table` peut porter les balises de la table : `@table tags=a,b,c`. Provisa les applique au premier enregistrement de la table, comme des balises fournies par sa source. La syntaxe est la même dans tous les langages. Chaque SDK écrit la même ligne à partir d'une liste de noms : `@table(tags=["a", "b"])` en Python, `table(fn, { tags: ["a", "b"] })` en TypeScript, `provisa.Tags("a", "b")` donné à `provisa.Table` en Go, et `table!(f, tags = ["a", "b"])` en Rust.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran.

        @table tags=technical
        """
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    @table(tags=["technical"])
    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran."""
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

- Chaque nom est une balise qui existe déjà, intégrée ou créée par votre organisation, et qui s'applique à une table. L'enregistrement refuse toute autre balise, en nommant la source et la balise.
- Elles sont appliquées une seule fois, au premier enregistrement de la table. Une synchronisation ultérieure du code ne les réapplique pas et ne les retire pas, donc une balise que quelqu'un retire reste retirée.
- Écrivez `tags=` une seule fois par fonction, les noms séparés par des virgules sans espaces. Un second `tags=`, un nom vide, un nom écrit deux fois ou un autre texte après `@table` est refusé, en nommant la fonction.
- Les balises sont sur la table. Une colonne ne reçoit aucune balise de cette façon.

### Paramètres {: #parameters }

Une fonction `@table` ou `@stream` prend jusqu'à deux paramètres, dans cet ordre :

- **Ses entrées** : un objet dont les champs sont les paramètres de la table. En Python, c'est une dataclass, un `TypedDict`, un `NamedTuple` ou un modèle Pydantic ; en TypeScript, une interface ou un alias de type.
- **Son contexte de lecture** : un `ReadContext`, ce que la lecture demande aux lignes (voir [Le contexte de lecture](#read-context)).

L'un ou l'autre peut être omis. Toute autre signature est refusée, en nommant la fonction. Celle-ci note un compte :

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Risk:
        score: float
        reasons: list[str]


    @dataclass
    class RiskInputs:
        account_id: str


    def churn_risk(inputs: RiskInputs) -> list[Risk]:
        """Churn risk of one account.

        @table
        """
        return [Risk(score=0.82, reasons=["no logins in 30 days"])]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Risk:
        score: float
        reasons: list[str]


    @dataclass
    class RiskInputs:
        account_id: str


    @table
    def churn_risk(inputs: RiskInputs) -> list[Risk]:
        """Churn risk of one account."""
        return [Risk(score=0.82, reasons=["no logins in 30 days"])]
    ```

Chaque champ de l'objet d'entrées est un paramètre. En GraphQL, un paramètre est un argument de champ :

```graphql
{
  churnRisk(account_id: "A-1042") {
    score
    reasons
  }
}
```

En SQL, c'est une condition `_nf_` :

```sql
SELECT score, reasons
FROM accounts.churn_risk
WHERE _nf_account_id = 'A-1042'
```

- Un champ sans valeur par défaut est obligatoire. Une lecture qui l'omet est refusée avant l'exécution de votre code.
- Un champ avec une valeur par défaut est facultatif. Omettez-le et votre valeur par défaut s'applique.
- La documentation propre d'un champ (un `Field(description=...)` Pydantic, un commentaire de documentation sur une propriété TypeScript) devient la description de son paramètre.
- Un steward peut quand même rendre obligatoire un paramètre facultatif.
- Un paramètre est une entrée, jamais un filtre. Un champ nommé comme une colonne renvoyée, tel que `region`, est l'entrée `_nf_region`. Une condition sur la colonne `region` atteint votre fonction par son contexte de lecture.

Les commandes et les fonctions `@columns` gardent leurs propres paramètres, chacun son propre argument.

### Ce qui parvient à votre fonction {: #what-reaches-your-function }

Un appel reçoit les entrées de la lecture et son contexte de lecture, et rien d'autre de la requête. Votre fonction ne voit jamais qui demande. L'identité et les rôles de l'appelant restent chez Provisa, qui gouverne les lignes que renvoie votre fonction.

### Le contexte de lecture {: #read-context }

Une fonction qui déclare un paramètre `ReadContext` est informée de ce que la lecture demande à ses lignes :

| Champ | Contient |
|---|---|
| `filters` | Chaque condition que la lecture pose sur une colonne renvoyée : `column`, `op` (`eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `in`, `like`) et `value` |
| `order_by` | Les clés de tri de la lecture : `column`, `descending`, `nulls_first` |
| `limit` | Le plus grand nombre de lignes que la lecture garde, son décalage compris ; aucun quand toutes les lignes comptent |
| `columns` | Les colonnes renvoyées que nomme la lecture |
| `keys` | Les clés de jointure d'un `@loader` (voir [Clés par lots](#batched-keys)) ; aucune sinon |

=== "Docstring"

    ```python
    from collections.abc import Iterator
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderInputs:
        region: str = "EU"


    def orders(inputs: OrderInputs, context: ReadContext) -> Iterator[Order]:
        """Orders of one region.

        @table
        """
        query = api.orders(region=inputs.region)
        for f in context.filters:
            if f.column == "status" and f.op == "eq":
                query = query.where(status=f.value)  # fetch only what the read keeps
        yield from query
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Stream, table
    from provisa_services import ReadContext


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderInputs:
        region: str = "EU"


    @table
    def orders(inputs: OrderInputs, context: ReadContext) -> Stream[Order]:
        """Orders of one region."""
        query = api.orders(region=inputs.region)
        for f in context.filters:
            if f.column == "status" and f.op == "eq":
                query = query.where(status=f.value)  # fetch only what the read keeps
        yield from query
    ```

En TypeScript, `import type { ReadContext } from "@provisa/services"`. En Go, le paramètre qui suit la structure d'entrées est un `provisa_services.ReadContext`, dont les champs sont `Filters`, `OrderBy`, `Limit` (nil quand toutes les lignes comptent), `Columns` et `Keys`.

Tout ce que contient le contexte est une indication. Provisa applique l'instruction entière aux lignes que renvoie votre fonction, donc une fonction peut en ignorer n'importe quelle partie, ou assouplir un filtre, et renvoyer quand même la bonne réponse. Une règle vaut pour la limite :

- **Si vous appliquez la limite, appliquez d'abord chaque filtre et le tri.** Sinon, ignorez-la. Une fonction qui coupe à la limite avant un filtre laisserait Provisa avec trop peu de lignes.

Provisa ne donne une limite que si la lecture limite les lignes propres de la table : une lecture de la table seule, sans regroupement, agrégat, fenêtre ni `DISTINCT`, où chaque condition est l'un des filtres et chaque clé de tri est une colonne. Un filtre est donné quand il compare une colonne renvoyée à une valeur, dans une condition jointe aux autres par `AND`. Une condition sous `OR` ou `NOT`, ou sur une expression, n'est pas donnée, et une limite qui la suit non plus.

Le contexte est valable pour une lecture qui va droit à votre fonction, et pour une que le moteur envoie à l'hôte d'une source construite. Une lecture qui dépose votre table donne un contexte vide, et votre fonction renvoie toute la table pour ses entrées (voir [Lire une table](#reading-a-table)).

### Clés par lots : `@loader` {: #batched-keys }

Une jointure peut atteindre une table de code, les lignes d'une autre table fournissant ses paramètres : des clients joints à leur score d'attrition, par exemple. Par défaut, Provisa appelle la fonction une fois pour chaque ensemble distinct d'entrées que donnent les lignes de jointure, et envoie tous ces appels au worker en une seule requête.

Une fonction marquée `@loader` est appelée une fois par lot à la place, le modèle que le DataLoader de GraphQL a rendu familier.

- **Ce qu'elle reçoit.** Les clés du lot arrivent dans son contexte de lecture, `context.keys` : une table de hachage, un dict (un objet en TypeScript) d'un hachage stable de chaque clé vers la clé elle-même. Une clé est un objet JSON qui contient les valeurs des lignes de jointure pour les entrées de la fonction. L'objet d'entrées lui-même reste à ses valeurs par défaut.
- **Dédoublonnée.** Chaque combinaison distincte de valeurs apparaît une fois.
- **Creuse.** Un champ sans valeur est omis de la clé, de sorte que la valeur par défaut de la fonction s'applique, comme pour un appel unique.
- **Ce qu'elle renvoie.** Une table de hachage de chaque clé reçue vers les lignes de cette clé : des lignes ordinaires de la table, aucune ou plusieurs. Provisa donne les lignes de chaque clé à chaque ligne de jointure qui partageait la clé.
- **Appariées par hachage.** La fonction complète les champs manquants d'une clé creuse avec des valeurs par défaut, donc les valeurs qu'elle voit diffèrent de celles de la ligne de jointure. Provisa calcule le hachage, et la fonction ne fait que renvoyer en écho les clés reçues.
- **Typée comme d'habitude.** La fonction déclare toujours son type de ligne seul, une liste de lignes. Go n'a pas d'union d'une liste et d'une table de hachage, donc un loader Go déclare `map[string][]T` (voir [Go](#go)).
- **Taille de lot.** Plafonnez-la, comme le `maxBatchSize` de DataLoader, avec `@loader 100` à la place de `@loader`. Provisa découpe alors les clés en lots de cette taille et fusionne les réponses par hachage. Sans taille, un lot contient toutes les clés.
- **Refusés.** Un `@loader` sans paramètre `ReadContext`, une taille qui n'est pas un entier positif, deux tailles sur une même fonction, et `@loader` sur autre chose qu'une `@table`.

Employez `@loader` quand un appel sur plusieurs clés fait mieux que plusieurs appels sur une seule :

- Noter un modèle sur tout un lot en une seule passe vectorisée.
- Regrouper les requêtes vers une API ou un modèle de langage qui accepte plusieurs entrées à la fois.
- Préparer une fois par lot, comme charger un modèle ou ouvrir une connexion.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None
        plan: str = "basic"
        region: str = "US"


    @dataclass
    class Score:
        customer_id: str
        score: float


    def churn_score(
        inputs: ScoreInputs, context: ReadContext
    ) -> list[Score] | dict[str, list[Score]]:
        """Churn score of each customer in the batch.

        @table
        @loader
        """
        given = {"customer_id": inputs.customer_id, "plan": inputs.plan, "region": inputs.region}
        keys = context.keys or {"": given}
        rows = {h: {"plan": "basic", "region": "US", **key} for h, key in keys.items()}
        scores = MODEL.predict(features(list(rows.values())))  # one vectorized call for the batch
        out = {h: [Score(r["customer_id"], s)] for (h, r), s in zip(rows.items(), scores)}
        return out if context.keys else out[""]  # a loader call returns the hash of key to rows
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table
    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None
        plan: str = "basic"
        region: str = "US"


    @dataclass
    class Score:
        customer_id: str
        score: float


    @table(loader=True)
    def churn_score(
        inputs: ScoreInputs, context: ReadContext
    ) -> list[Score] | dict[str, list[Score]]:
        """Churn score of each customer in the batch."""
        given = {"customer_id": inputs.customer_id, "plan": inputs.plan, "region": inputs.region}
        keys = context.keys or {"": given}
        rows = {h: {"plan": "basic", "region": "US", **key} for h, key in keys.items()}
        scores = MODEL.predict(features(list(rows.values())))  # one vectorized call for the batch
        out = {h: [Score(r["customer_id"], s)] for (h, r), s in zip(rows.items(), scores)}
        # A loader call returns the hash of each key to its rows; a single call returns the rows.
        return out if context.keys else out[""]
    ```

    `@table(loader=100)` équivaut à `@loader 100`.

Jointe à une table de clients, son contexte contient des clés comme `{"9f2c...": {"customer_id": "637", "plan": "pro", "region": "EU"}, "41ab...": {"customer_id": "638"}, ...}`. La seconde clé ne porte que `customer_id`, donc son plan et sa région prennent les valeurs par défaut. La fonction renvoie `{"9f2c...": [...], "41ab...": [...], ...}`.

### Transformations de colonnes : `@columns` {: #column-transforms }

Une fonction marquée `@columns` calcule de nouvelles colonnes à partir des colonnes de lignes que vous avez déjà, comme découper une adresse en ses parties, classer une description ou enrichir un nom. Elle prend un lot de lignes et renvoie un résultat par ligne, dans le même ordre.

Chaque paramètre est une colonne d'entrée, donnée comme liste des valeurs de ce lot dans l'ordre des lignes. La fonction renvoie une liste avec un objet par ligne d'entrée, et les champs de l'objet sont les colonnes de sortie. En Python :

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Address:
        street: str
        city: str
        country: str


    def clean_address(raw_address: list[str]) -> list[Address]:
        """Each raw address of the batch, as its parts.

        @columns
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Batch, Results, columns


    @dataclass
    class Address:
        street: str
        city: str
        country: str


    @columns
    def clean_address(raw_address: Batch[str]) -> Results[Address]:
        """Each raw address of the batch, as its parts."""
        ...
    ```

En TypeScript, déclarez-la comme `clean_address(raw_address: string[]): Promise<Address[]>` avec `@columns` dans son JSDoc.

Vous l'enregistrez comme commande, une à la fois comme toute autre. Sur la page **Commands**, choisissez la source, et ses fonctions `@columns` sont proposées au choix. La déclaration de la fonction fournit les colonnes d'entrée et de sortie. Enregistrez-la dans un domaine avec les rôles qui peuvent l'employer.

Appliquez-la dans une liste de sélection, et ses colonnes de sortie prennent la place de l'appel :

```sql
SELECT id, clean_address(raw_address) FROM suppliers
```

Cela répond `id, street, city, country`. Renommez les sorties dans une requête externe si vous voulez d'autres noms. L'appel doit être un élément de la liste de sélection propre à l'instruction ou de celle d'une CTE (voir [Transformations de colonnes dans les CTE](#column-transforms-in-ctes) ci-dessous). Un appel dans un `WHERE`, un `JOIN`, un `GROUP BY` ou à l'intérieur d'une autre expression est refusé, de même qu'un alias sur l'appel. Chaque colonne de sortie est une étape nommée de la traçabilité de la projection.

**Streaming.** Les transformations de colonnes sont diffusées en continu. L'instruction lit son entrée comme lots d'enregistrements Arrow ; chaque lot est coupé à 1 000 lignes avant d'être envoyé à un worker, et les colonnes de sortie du worker sont transmises dès que ce lot est répondu. Le résultat n'est jamais matérialisé en entier, donc la mémoire reste plate quel que soit le nombre de lignes, et les premières lignes atteignent l'appelant avant que les dernières soient lues. L'ordre est conservé.

Les workers exécutent des lots en parallèle quand vous en définissez plusieurs dans le formulaire de la source (`workers` dans son mapping, voir [Mode dev et workers](#workers)) ; chaque worker ajouté ajoute du débit. Une fonction qui ne garde aucun état entre les appels en profite le plus. Un lot répondu avec un nombre de résultats différent du nombre de lignes reçues est refusé, en nommant la fonction.

La fonction peut appeler les services de Provisa, dont le service LLM, de sorte qu'un seul appel de modèle peut nettoyer, classer ou enrichir tout un lot. Chaque appel est mesuré et plafonné contre la source comme n'importe lequel de ses autres appels ([Appeler un modèle](#calling-a-model)).

Une vue qui applique une transformation de colonnes est déposée, que vous la déclariez ou non vue matérialisée. Provisa la construit comme il construit une vue matérialisée, en appelant la fonction sur les lignes de la vue par lots et en stockant le résultat, et la vue est lue depuis cette table stockée. Une instruction peut alors filtrer, joindre ou regrouper sur les colonnes de sortie comme sur toute autre. Les sorties sont recalculées à chaque rafraîchissement de la vue, comme le déclare sa fraîcheur. Elles n'ont aucun calendrier propre.

#### Transformations de colonnes dans les CTE {: #column-transforms-in-ctes }

Une transformation de colonnes peut aussi apparaître dans une expression de table commune (CTE). La CTE devient une étape préparée. Provisa l'exécute d'abord seule, en lisant son entrée, en envoyant les lignes à la fonction par lots de 1 000 lignes et en déposant les lignes enrichies dans une table temporaire de session. Le reste de l'instruction s'exécute ensuite contre cette table.

```sql
WITH enriched AS (
    SELECT id, region, clean_address(raw_address) FROM suppliers
)
SELECT region, COUNT(*) AS n
FROM enriched
WHERE country = 'DE'
GROUP BY region
```

Le filtre `WHERE country = 'DE'` ne peut pas passer au-delà de la transformation (la colonne est calculée), donc il s'exécute après la préparation de la CTE. Mais les conditions sur des colonnes d'entrée peuvent descendre dans la lecture de la CTE, et une clé de jointure d'une autre partie de l'instruction peut restreindre les lignes de la CTE avant l'appel de la fonction, de sorte que seules les lignes que l'instruction emploie réellement sont enrichies.

Deux règles de descente s'appliquent :

- Une condition sur une colonne d'entrée dont la valeur est connue avant l'exécution de l'instruction (un littéral, un paramètre lié, une variable de session) est poussée aussitôt dans la lecture de la CTE.
- Quand la CTE est jointe en jointure interne à une autre relation sur ses colonnes d'entrée, ce côté s'exécute d'abord et ses clés restreignent la lecture de la CTE.

Chaque règle n'est appliquée que là où elle laisse la réponse inchangée. Une condition sur une colonne de sortie calculée, une condition sous `OR` et une jointure externe ne déclenchent pas de descente.

Les instructions sans transformation de colonnes sont compilées et exécutées exactement comme avant ; la logique de préparation n'est entrée que lorsqu'une transformation est appelée.

### Écrire dans une table : les commandes {: #writes }

Les écritures SQL et GraphQL vers une table de code vont aux commandes de sa source. Une `@command` est liée à une opération de table par son type d'entrée :

| Opération | La commande prend |
|---|---|
| `INSERT` | `rows` : une liste du type de ligne de la table |
| `UPDATE` | `keys` et `changes` : une liste de valeurs de clé primaire de la table, puis un objet avec certains champs du type de ligne, chacun facultatif |
| `DELETE` | `keys` |

Une valeur de clé est un objet des colonnes de clé de la table, ou la valeur elle-même quand la clé est une seule colonne. La table a besoin d'une clé primaire pour une mise à jour ou une suppression.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderChanges:
        status: str | None = None
        total: float | None = None


    def add_orders(rows: list[Order]) -> int:
        """@command"""
        return api.create(rows)


    def set_orders(keys: list[int], changes: OrderChanges) -> int:
        """@command"""
        return api.update(keys, changes)


    def remove_orders(keys: list[int]) -> int:
        """@command"""
        return api.delete(keys)
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderChanges:
        status: str | None = None
        total: float | None = None


    @command
    def add_orders(rows: list[Order]) -> int:
        return api.create(rows)


    @command
    def set_orders(keys: list[int], changes: OrderChanges) -> int:
        return api.update(keys, changes)


    @command
    def remove_orders(keys: list[int]) -> int:
        return api.delete(keys)
    ```

L'écriture fonctionne comme pour toute table :

- Une écriture est gouvernée comme toute écriture : la restriction d'écriture du rôle nomme les colonnes qu'il peut définir, et ses règles de ligne sont ajoutées au `WHERE` d'une mise à jour ou d'une suppression.
- Les lignes d'un `INSERT` atteignent la commande d'insertion par lots.
- Un `UPDATE` ou un `DELETE` lit d'abord les lignes qu'il touche : une lecture ordinaire des colonnes de clé de la table sur le `FROM` et le `WHERE` propres de l'instruction, jointures comprises, routée comme toute lecture. La commande est ensuite appelée avec ces clés. Une mise à jour dont le `SET` est calculé par ligne (`SET total = total * 2`) est appelée une fois pour chaque ensemble distinct de changements.
- Le nombre de lignes affectées est le nombre de lignes écrites ou de clés données.
- Une mutation GraphQL sur la table suit le même chemin.
- La lecture et l'appel ne forment pas une seule transaction, donc une ligne peut changer entre les deux.

Quand deux commandes conviennent à une même opération, balisez celle qui convient avec `@insert <table>`, `@update <table>` ou `@delete <table>`, où `<table>` est la fonction `@table` de la table. Deux commandes qui conviennent sans balise sont refusées à l'enregistrement de la table, de même qu'une balise sur une commande qui ne convient pas. Une écriture vers une table sans commande liée est refusée, en nommant l'opération.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    def import_orders(rows: list[Order]) -> int:
        """The insert of orders.

        @command
        @insert orders
        """
        return api.create(rows)
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @command(insert="orders")
    def import_orders(rows: list[Order]) -> int:
        """The insert of orders."""
        return api.create(rows)
    ```

    `@command(update="orders")` et `@command(delete="orders")` sont les deux autres.

### Relier deux tables : les resolvers de code {: #code-resolvers }

Parfois, des valeurs de colonne égales ne disent pas quelles lignes de deux tables vont ensemble. Un magasin se trouve dans une région, un document ressemble à un autre, ou un nom correspond presque. Un resolver de code en décide avec votre propre algorithme. C'est une `@query` qui prend la table source et la table cible comme ses deux paramètres de table, dans cet ordre, et renvoie une ligne par correspondance. Chaque ligne porte la clé de chaque côté et toute autre colonne que vous calculez, comme un score.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int
        lat: float
        lon: float


    @dataclass
    class Region:
        id: int
        polygon: str


    @dataclass
    class Match:
        store_id: int
        region_id: int
        score: float


    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        """@query"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int
        lat: float
        lon: float


    @dataclass
    class Region:
        id: int
        polygon: str


    @dataclass
    class Match:
        store_id: int
        region_id: int
        score: float


    @query
    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        ...
    ```

Enregistrez la fonction comme commande. Puis, sur la page Relationships, ajoutez une relation dont le type de cible est **Code resolver**. Choisissez la table source et sa clé, la table cible et sa clé, le resolver, et les colonnes de ses lignes qui contiennent chaque clé. Provisa conserve ce choix sous forme d'objets de genres qu'il connaît déjà :

- une vue matérialisée sur l'appel du resolver, `SELECT * FROM stores_in_regions('retail.stores', 'geo.regions') AS m`, nommée par l'identifiant que vous donnez ;
- `<id>`, une relation à jonction de la table source vers la table cible à travers cette vue. Cypher la sert comme une arête nommée par l'identifiant en majuscules, avec les autres colonnes de la correspondance comme propriétés : `MATCH (s)-[m:STORE_REGIONS]->(r) RETURN s.id, m.score, r.name`. GraphQL la sert comme un champ nommé par l'identifiant qui atteint les lignes cibles appariées : `stores { store_regions { name } }`. Le score n'est pas un champ GraphQL ; lisez-le en Cypher. La vue n'est pas un nœud Cypher.

- **Déposée.** Les correspondances sont conservées comme table. Provisa les recalcule quand l'une ou l'autre table change, et au plus tard après l'intervalle de rafraîchissement. Une vue sur un appel de commande compte les tables que l'appel reçoit comme ses entrées. Les correspondances ne peuvent pas être calculées à chaque lecture : Provisa exécute un appel de commande avant de développer les vues qu'une instruction lit, donc une vue tenue seulement comme SQL n'appellerait jamais son resolver.
- **Gouvernée.** La construction lit les deux tables en tant qu'administrateur de l'organisation, comme la construction de toute vue matérialisée. Une colonne de la vue est visible aux rôles qui voient les deux clés. Suivre `<id>` lit la vue et la table cible sous les règles de ligne et la visibilité de colonnes propres au lecteur.
- **Refusée.** Une commande qui n'est pas une `@query` de code, qui ne prend pas exactement deux tables, qui prend tout autre argument, ou dont les lignes n'ont pas l'une ou l'autre clé est refusée à l'enregistrement de la relation, avec la raison.
- **Un seul objet.** La vue et la relation portent l'identifiant de l'ensemble, et vous ne les changez ou retirez qu'en tant qu'ensemble. La page Relationships propose **Change code resolver** et **Retire code resolver** sur la relation. Modifier ou supprimer l'une des deux sur sa propre page est refusé, en nommant l'ensemble. Retirer l'ensemble retire les deux, et leurs noms restent pris.

#### Conserver les correspondances de façon incrémentale : `@change` {: #code-resolver-change }

Par défaut, chaque rafraîchissement exécute de nouveau le resolver et remplace toutes les correspondances. Quand cela coûte trop cher, ajoutez une seconde fonction à la même source, marquée `@change`. Provisa ne lui demande alors que les correspondances qui ont changé depuis la dernière exécution.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int


    @dataclass
    class Region:
        id: int


    @dataclass
    class Changed:
        store_id: int
        region_id: int
        removed: bool
        seq: int


    def store_regions_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``.

        @change table=store_regions
        @change key=store_id,region_id
        @change removed=removed
        @change cursor=seq
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import change
    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int


    @dataclass
    class Region:
        id: int


    @dataclass
    class Changed:
        store_id: int
        region_id: int
        removed: bool
        seq: int


    @change(table="store_regions", key=["store_id", "region_id"], removed="removed", cursor="seq")
    def store_regions_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``."""
        ...
    ```

Les `Store` et `Region` propres à la fonction ne nomment que les colonnes de clé qu'elle lit.

Les quatre lignes de balise énoncent ce que vous seul savez.

| Ligne | Énonce |
|---|---|
| `table=` | La table déposée que cette fonction maintient fraîche. Pour un resolver de code, c'est l'identifiant que vous avez donné à l'ensemble. |
| `key=` | Les colonnes qui identifient une correspondance, séparées par des virgules. |
| `removed=` | La colonne qui est vraie quand une correspondance ne tient plus. |
| `cursor=` | La colonne dont la valeur ordonne les changements. |

La fonction prend les deux tables du resolver et un paramètre de plus, le curseur. Provisa passe la plus grande valeur de curseur qu'il a stockée après la dernière exécution réussie. Votre fonction renvoie les correspondances qui ont changé après elle. Provisa fait un upsert de chaque ligne renvoyée par sa clé et supprime la clé d'une ligne dont la colonne removed est vraie. La fonction n'apprend jamais où les correspondances sont stockées.

À la première exécution et à chaque reconstruction complète, Provisa ne passe aucun curseur, et votre fonction renvoie chaque correspondance. Une seule fonction sert les deux cas, donc écrivez la branche sans curseur pour renvoyer le résultat complet.

Activez-le dans le formulaire du resolver de code sur la page Relationships. Cochez **Keep matches incrementally**, puis définissez **Whole rebuild every (seconds)**. L'intervalle est obligatoire. Une reconstruction complète corrige tout ce que les changements ont manqué, et Provisa n'enregistre pas le réglage sans elle. Un rafraîchissement complet de la vue par un administrateur est aussi une reconstruction complète.

Une vue que vous définissez vous-même sur une commande de code a le même réglage dans son onglet **Load**, comme **Incremental maintenance** avec son propre **Whole rebuild every (seconds)**.

- **Indisponible sans `@change`.** Quand la source du resolver ne déclare aucune fonction `@change` pour la table, la case est désactivée et son icône d'aide le dit. Un enregistrement qui l'active par une autre voie, comme l'API, est refusé avec la même raison.
- **Désactivé veut dire entier.** Avec le réglage désactivé, chaque rafraîchissement exécute la fonction propre du resolver et `@change` n'est jamais appelée.
- **Résultats refusés.** Un rafraîchissement échoue, n'applique rien et garde l'ancien curseur quand une ligne renvoyée n'a pas de colonne de clé, quand une clé apparaît deux fois dans un même résultat, ou quand un curseur renvoyé précède celui qui est stocké. La dernière erreur de la vue nomme la fonction et le défaut de la ligne.

### D'où vient le code {: #where-the-code-comes-from }

- **Un paquet.** Un paquet npm pour Node, un paquet PyPI pour Python, ou un module Go pour Go, à une version exacte (celle d'un module Go est `v1.2.0`).
- **Un dépôt Git.** Un commit complet de 40 caractères, avec un sous-répertoire si le code n'est pas à la racine.
- **Un téléversement.** Un `.zip`, `.tgz` ou `.tar.gz` du code.
- **Un dossier sur votre machine.** **Choose folder** compresse le dossier dans votre navigateur, en laissant de côté `node_modules`, `.venv`, `__pycache__` et `.git`, et le téléverse comme archive de la source. Dans un navigateur qui peut conserver le dossier (Chrome, Edge), **Save** le compresse et l'envoie de nouveau ; un autre navigateur vous redemande le dossier.
- **Un répertoire sur le serveur.** Sur une installation à organisation unique, un répertoire sous ceux que l'opérateur autorise. Il est lu là où il se trouve, donc une modification est lue par la requête suivante. Un serveur de plusieurs organisations le refuse.

Toute origine sauf le répertoire du serveur est épinglée, de sorte que la source exécute exactement ce qui a été enregistré.

- **Module d'entrée.** Quand du code Python a plus d'un module de premier niveau, nommez celui par lequel entrer.
- **Paquet.** Le code Go est un module ; ses fonctions sont celles d'un paquet, le paquet racine du module sauf si vous en nommez un autre par son répertoire (`feeds`).
- **Ouvrir dans VS Code.** Un répertoire du serveur s'ouvre dans votre VS Code installé ; une origine Git s'ouvre à son commit sur vscode.dev. Un paquet ou un téléversement n'a pas de tel lien.

### Installer les dépendances {: #installing-dependencies }

Le code avec dépendances a besoin d'un fichier de verrouillage, et chaque installation le suit exactement. Sans lui, un paquet qui déclare des dépendances est refusé, et le refus vous dit d'en ajouter un.

| Environnement d'exécution | Fichier de verrouillage |
|---|---|
| Node.js | `package-lock.json` ou `npm-shrinkwrap.json` |
| Bun | `bun.lock` ou `bun.lockb` |
| Deno | `deno.lock` |
| Python | `uv.lock` (avec son `pyproject.toml`), `pylock.toml`, ou un `requirements.txt` avec `--hash` sur chaque ligne |
| Go | `go.sum` |

- **Fourni ou donné.** Le code qui porte son propre fichier de verrouillage s'installe à partir de lui : un dépôt Git, un téléversement ou un dossier qui en a un, ou un paquet npm dont l'auteur a publié `npm-shrinkwrap.json` (npm ne publie jamais `package-lock.json`). La plupart des paquets npm, et les paquets Python de PyPI, n'en portent aucun, donc donnez-en un à côté.
- **Pourquoi c'est important.** Sans lui, deux installations du même code peuvent différer, et un test qui passe aujourd'hui peut échouer demain à cause d'une nouvelle version d'une dépendance.
- **Une image construite est déjà figée.** Une fois que vous [construisez l'image de la source](#running-on-a-remote-host), ses dépendances sont à l'intérieur. Un fichier de verrouillage compte pour le mode dev et pour chaque nouvelle construction.
- **Aucun script d'installation.** npm installe avec `--ignore-scripts`, et Python n'installe que des wheels, sans jamais construire depuis une distribution source. Go n'exécute aucun code pendant qu'il récupère les modules, et chaque module est vérifié contre le `go.sum` du code ; un module qu'il ne couvre pas est refusé par son nom.
- **Vos registres.** Les paquets viennent des registres npm, index PyPI, proxys de modules Go et hôtes Git propres à votre organisation, saisis une fois sous **Admin → Package registries**. Le registre npm public, PyPI et le proxy de modules Go public n'ont besoin d'aucune entrée. Voir [Registres de paquets](package-registries.md).
- **En cache.** Une installation est mise en cache par le hachage du contenu du code, donc le même code ne s'installe qu'une fois.

Le formulaire de la source affiche un lien vers la section de référence du langage que vous choisissez : Python, Node, Go, Rust ou Spark. Le lien s'ouvre dans la page Docs de l'application à cette section.

### Node {: #node }

- Le code Node s'exécute sur Node.js, Bun ou Deno, selon votre choix.
- Les balises vont dans le JSDoc, et les types viennent de TypeScript.

Le compte noté en TypeScript :

=== "JSDoc"

    ```typescript
    export interface Risk {
      score: number;
      reasons: string[];
    }

    export interface RiskInputs {
      account_id: string;
    }

    /** Churn risk of one account.
     * @table
     */
    export async function churnRisk(inputs: RiskInputs): Promise<Risk[]> {
      return [{ score: 0.82, reasons: ["no logins in 30 days"] }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Risk {
      score: number;
      reasons: string[];
    }

    export interface RiskInputs {
      account_id: string;
    }

    /** Churn risk of one account. */
    export const churnRisk = table(async function churnRisk(inputs: RiskInputs): Promise<Risk[]> {
      return [{ score: 0.82, reasons: ["no logins in 30 days"] }];
    });
    ```

    Chaque enveloppe renvoie la fonction qu'on lui donne. Son type porte la balise, ce qui est tout ce que les déclarations en gardent, donc l'export est une `const`.

Le `churnScore` par lots en TypeScript :

=== "JSDoc"

    ```typescript
    import type { ReadContext } from "@provisa/services";

    declare function predict(rows: object[]): Promise<number[]>; // your model client

    export interface ScoreInputs {
      customer_id?: string;
      plan?: string;
      region?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch.
     * @table
     * @loader
     */
    export async function churnScore(
      { customer_id = "", plan = "basic", region = "US" }: ScoreInputs,
      context: ReadContext,
    ): Promise<Score[] | Record<string, Score[]>> {
      const keys = context.keys ?? { "": { customer_id, plan, region } };
      const rows = Object.entries(keys).map(([h, key]) => ({
        h,
        customer_id: String(key.customer_id),
        plan: String(key.plan ?? "basic"),
        region: String(key.region ?? "US"),
      }));
      const scores = await predict(rows); // one call for the whole batch
      const out: Record<string, Score[]> = Object.fromEntries(
        rows.map((row, i) => [row.h, [{ customer_id: row.customer_id, score: scores[i] }]]),
      );
      // A loader call returns the hash of each key to its rows; a single call returns the rows.
      return context.keys ? out : out[""];
    }
    ```

=== "SDK"

    ```typescript
    import { table, type ReadContext } from "@provisa/sdk";

    declare function predict(rows: object[]): Promise<number[]>; // your model client

    export interface ScoreInputs {
      customer_id?: string;
      plan?: string;
      region?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch. */
    export const churnScore = table(
      async function churnScore(
        { customer_id = "", plan = "basic", region = "US" }: ScoreInputs,
        context: ReadContext,
      ): Promise<Score[] | Record<string, Score[]>> {
        const keys = context.keys ?? { "": { customer_id, plan, region } };
        const rows = Object.entries(keys).map(([h, key]) => ({
          h,
          customer_id: String(key.customer_id),
          plan: String(key.plan ?? "basic"),
          region: String(key.region ?? "US"),
        }));
        const scores = await predict(rows); // one call for the whole batch
        const out: Record<string, Score[]> = Object.fromEntries(
          rows.map((row, i) => [row.h, [{ customer_id: row.customer_id, score: scores[i] }]]),
        );
        // A loader call returns the hash of each key to its rows; a single call returns the rows.
        return context.keys ? out : out[""];
      },
      { loader: true },
    );
    ```

    `{ loader: 100 }` équivaut à `@loader 100`.

### Go {: #go }

- Le code Go s'exécute comme un seul programme : Provisa compile votre paquet dans son hôte une fois par version du code, avec la chaîne d'outils Go épinglée (1.27.3). Un `go.mod` qui demande un Go plus récent est refusé.
- Les balises vont dans le commentaire de documentation, chacune sur sa propre ligne, et les types viennent de la signature de la fonction. Une fonction exportée est proposée ; une méthode ou une fonction non exportée ne l'est pas.
- Une fonction prend d'abord un `context.Context` facultatif, annulé quand la lecture s'arrête, puis une structure de ses entrées, puis le contexte de lecture, un `provisa_services.ReadContext`. Chacun des trois peut être omis. Un champ pointeur des entrées est une entrée facultative ; tout autre champ est obligatoire.
- Un champ est nommé comme `encoding/json` le nomme : son étiquette `json`, sinon son nom Go.
- Une `@table` renvoie `[]T`, `([]T, error)`, `iter.Seq[T]` ou `iter.Seq2[T, error]`. Un `@stream` renvoie `iter.Seq2[T, error]` ; une ligne qu'il produit avec une erreur termine le flux avec cette erreur.
- Un type `string` avec ses propres constantes est une énumération de celles-ci ; `time.Time` est un horodatage.
- Un `@loader` prend le contexte de lecture et renvoie `map[string][]T`, la table de hachage de chaque clé reçue vers les lignes de cette clé, avec ou sans erreur. Go n'a pas d'union d'une liste et d'une map, donc une lecture qui n'est pas celle d'une jointure ne donne aucune clé, et les lignes du loader sont celles de chaque clé qu'il répond.
- `@discover` n'est pas proposé pour Go : il n'est lu que depuis une source de code Python.

Le compte noté en Go :

=== "Commentaire de documentation"

    ```go
    package scoring

    import "context"

    type Risk struct {
    	Score   float64  `json:"score"`
    	Reasons []string `json:"reasons"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    //
    // @table
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82, Reasons: []string{"no logins in 30 days"}}}, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Risk struct {
    	Score   float64  `json:"score"`
    	Reasons []string `json:"reasons"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82, Reasons: []string{"no logins in 30 days"}}}, nil
    }

    var _ = provisa.Table[RiskInputs, Risk](ChurnRisk)
    ```

L'onglet SDK enregistre la fonction avec `provisa.dev/sdk/go`, un module ordinaire que requiert votre `go.mod` et que `go.sum` épingle. Un enregistrement est un `var _ =` de niveau paquet dont la valeur nomme une fonction exportée de premier niveau du paquet ; Provisa le lit comme les balises qu'il représente, quel que soit le nom donné à l'import :

| Enregistrement | Balise |
|---|---|
| `provisa.Table[I, R](F)`, `provisa.Stream[I, R](F)` | `@table`, `@stream` |
| `provisa.Command(F)`, `provisa.Query(F)`, `provisa.Columns(F)` | `@command`, `@query`, `@columns` |
| `provisa.OnStart(F)`, `provisa.OnStop(F)`, `provisa.Health(F)` | `@on-start`, `@on-stop`, `@health` |
| `provisa.Change(F, "t", []string{"k"}, "removed", "seq")` | `@change table=t`, `key=k`, `removed=removed`, `cursor=seq` |
| option `provisa.Requires("NAME")`, `provisa.Requires("NAME", provisa.Secret)` | `@requires NAME`, `@requires NAME:secret` |
| option de table `provisa.Loader()`, `provisa.Loader(N)` | `@loader`, `@loader N` |
| option de commande `provisa.Insert("t")`, `provisa.Update("t")`, `provisa.Delete("t")` | `@insert t`, `@update t`, `@delete t` |

- `I` est la structure d'entrées, `provisa.NoInputs` quand la fonction n'en prend aucune, et `R` est la ligne. Go n'infère ni l'un ni l'autre par les contraintes du SDK, donc vous les écrivez.
- Le compilateur vérifie la signature d'une fonction `Table`, `Stream`, `OnStart`, `OnStop` ou `Health` contre les règles de sa balise. Une fonction de commande, de requête, de transformation de colonnes ou de changement peut prendre n'importe quels paramètres, donc Provisa les vérifie à la lecture du code.
- Les arguments de chaque option sont des constantes. Un enregistrement qui nomme une fermeture, une méthode ou une variable, une option qui n'est pas une constante, et un appel du SDK hors d'un enregistrement de niveau paquet sont refusés, chacun nommé.
- `provisa.TableRef[Row]` est une table que prend une commande ou une requête. Une source à commentaires de documentation déclare à la place son propre type générique `TableRef` ; Provisa connaît l'un et l'autre par leur nom.
- Les alias de colonne `provisa.Text`, `BigInt`, `Double`, `Boolean`, `Timestamp` et `Json` sont les types Go qu'ils nomment.
- `provisa.ReadContext` est le contexte de lecture qu'une écriture SDK prend, identique à `provisa_services.ReadContext` ; Provisa accepte l'un ou l'autre pour une fonction.

### Rust {: #rust }

- Le code Rust est une crate de bibliothèque. Provisa compile votre crate dans son hôte une fois par version du code, avec la chaîne d'outils Rust épinglée. Une `rust-version` plus récente que cette chaîne d'outils est refusée.
- Les balises vont dans le commentaire de documentation `///`, chacune sur sa propre ligne, et les types viennent de la signature de la fonction. Une `pub fn` à la racine de la crate est proposée ; une fonction dans un module, ou qui n'est pas `pub`, ne l'est pas.
- Une fonction `@table` ou `@stream` ne prend rien, une structure de ses entrées, son contexte de lecture, ou ses entrées puis son contexte de lecture. Un champ `Option` est une entrée facultative ; tout autre champ est obligatoire. Une commande prend ses paramètres par valeur, jamais empruntés.
- Le contexte de lecture est une structure que vous déclarez et nommez `ReadContext`, avec les champs du [contexte de lecture](#read-context) que vous lisez. Provisa la connaît par son nom et lui donne le contexte que serde en fait.
- Un champ est nommé comme serde le nomme : `rename`, `rename_all`, `skip`, `flatten` et `default` sont lus.
- Une `@table` renvoie un `Vec<T>` ou un `impl Iterator<Item = T>`. Un `@stream` renvoie un itérateur ; un élément qui est un `Result` termine le flux avec son erreur. Un `Result<T, E>` final est la façon dont une fonction échoue.
- Une énumération de variantes unitaires est une énumération de leurs noms. Le `DateTime` de chrono est un horodatage, `NaiveDate` une date, le `Decimal` de rust_decimal un numérique et le `Value` de serde_json du json.
- Une fonction n'est ni `async` ni générique.
- Un `@loader` renvoie une table de hachage de chaque clé vers les lignes de cette clé, un `HashMap<String, Vec<T>>` ou un `BTreeMap`. Une lecture de la table qui n'est pas celle d'une jointure ne donne aucune clé, et Provisa prend les lignes de chaque clé que la fonction répond.
- `@discover` n'est lu que depuis une source de code Python.

Le compte noté en Rust :

=== "Commentaire de documentation"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize)]
    pub struct Risk {
        pub score: f64,
        pub reasons: Vec<String>,
    }

    #[derive(Deserialize)]
    pub struct RiskInputs {
        pub account_id: String,
    }

    /// The churn risk of one account.
    ///
    /// @table
    pub fn churn_risk(inputs: RiskInputs) -> Result<Vec<Risk>, String> {
        let _ = inputs.account_id;
        Ok(vec![Risk { score: 0.82, reasons: vec!["no logins in 30 days".into()] }])
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize)]
    pub struct Risk {
        pub score: f64,
        pub reasons: Vec<String>,
    }

    #[derive(Deserialize)]
    pub struct RiskInputs {
        pub account_id: String,
    }

    /// The churn risk of one account.
    pub fn churn_risk(inputs: RiskInputs) -> Result<Vec<Risk>, String> {
        let _ = inputs.account_id;
        Ok(vec![Risk { score: 0.82, reasons: vec!["no logins in 30 days".into()] }])
    }

    provisa_sdk::table!(churn_risk);
    ```

L'onglet SDK enregistre la fonction avec la crate `provisa-sdk`, une dépendance ordinaire de votre `Cargo.toml` sans dépendances propres. Un enregistrement est une macro invoquée à la racine de la crate, qui nomme une `pub fn` à la racine de la crate. Provisa la lit comme les balises qu'elle représente :

| Enregistrement | Balise |
|---|---|
| `table!(f)`, `stream!(f)` | `@table`, `@stream` |
| `command!(f)`, `query!(f)`, `columns!(f)` | `@command`, `@query`, `@columns` |
| `on_start!(f)`, `on_stop!(f)`, `health!(f)` | `@on-start`, `@on-stop`, `@health` |
| `change!(f, table = "t", key = ["k"], removed = "r", cursor = "c")` | `@change table=t`, `key=k`, `removed=r`, `cursor=c` |
| option `requires = "NAME"`, `secret = "NAME"` | `@requires NAME`, `@requires NAME:secret` |
| option de commande `insert = "t"`, `update = "t"`, `delete = "t"` | `@insert t`, `@update t`, `@delete t` |
| option de table `loader = true`, `loader = N` | `@loader`, `@loader N` |

- Provisa connaît un enregistrement par son chemin : `provisa_sdk::table!`, le nom que votre `Cargo.toml` donne à la dépendance (`p = { package = "provisa-sdk", ... }` le rend `p::table!`), un `use provisa_sdk as p;` à la racine, ou un nom qu'amène un `use provisa_sdk::{table}` ou un `use provisa_sdk::*` à la racine. Le `use` propre à un module n'est pas suivi.
- Le compilateur vérifie la signature d'une fonction `table!`, `stream!`, `columns!`, `on_start!`, `on_stop!` ou `health!` contre les règles de sa balise, et que chaque option en est une que prend son enregistrement. Votre `ReadContext` est votre propre type ; Provisa vérifie donc, à la lecture du code, qu'une fonction de lecture le prend après ses entrées. Une fonction de commande, de requête ou de changement peut prendre n'importe quels paramètres, donc Provisa les vérifie à la lecture du code.
- La valeur de chaque option est un littéral. Un enregistrement qui nomme autre chose qu'une fonction par son nom, une option qui n'est pas un littéral, et une macro du SDK invoquée dans un module ou une fonction sont refusés, chacun nommé.
- Les alias `Rows<T>`, `Batch<T>` et `Results<T>` sont `Vec<T>`, et `Stream<T>` est `Box<dyn Iterator<Item = T>>`. Les alias de colonne `Text`, `BigInt`, `Double` et `Boolean` sont `String`, `i64`, `f64` et `bool`.
- Le SDK n'a ni `TableRef` ni `ReadContext` : l'hôte décode chaque argument et le contexte de lecture avec serde, et le SDK n'a aucune dépendance serde. Déclarez votre propre type générique `TableRef` et votre propre `ReadContext`, comme le fait une source à commentaires de documentation ; Provisa connaît chacun par son nom.

## Déploiement {: #deployment }

### Mode dev et workers {: #workers }

Une source s'exécute par défaut sur le serveur Provisa ; c'est le mode dev.

- Votre code s'exécute dans un processus worker propre, un par source et par version de son code dans chaque processus Provisa, démarré à son premier appel.
- Un worker qui plante fait échouer les appels en cours, en nommant la source et la fonction. L'appel suivant en démarre un nouveau.
- Un appel est annulé quand l'échéance de sa requête passe. Le worker reçoit l'ordre de l'arrêter, et la requête en attente est libérée aussitôt.

### Lire une table {: #reading-a-table }

La façon dont une lecture atteint votre fonction dépend de ce qu'elle lit d'autre :

- **Une lecture des tables d'une seule source de code** va droit à votre fonction. Rien n'est déposé. Provisa l'appelle avec les entrées de la lecture et son contexte de lecture, et applique l'instruction entière aux lignes qu'elle renvoie.
- **Une lecture qui joint d'autres tables** relève du moteur de fédération. La table d'une source en mode dev est déposée pour lui. Votre fonction reçoit les entrées de la lecture et un contexte vide, et renvoie toute la table pour elles, qui est conservée sous ces entrées pendant le TTL de cache de la table.
- **La table d'une source construite** dans une telle jointure est lue en direct depuis son hôte distant, que le moteur attache comme catalogue Postgres. L'hôte donne à votre fonction le contexte de lecture de la partie de l'instruction que le moteur lui envoie. Elle est déposée à la place quand sa source est répliquée ou plancher, quand la table est conservée définitivement, quand elle déclare un TTL de dépôt supérieur à 0, ou sur un moteur qui ne peut pas attacher un hôte.

Dans les deux cas, la visibilité, les masques et les règles de ligne s'appliquent aux lignes, comme pour toute table. Vous passez les arguments comme vous passez tout paramètre de table : des conditions `_nf_` en SQL, des arguments de champ en GraphQL.

### Exécuter sur un hôte distant {: #running-on-a-remote-host }

Quand votre code a besoin d'une machine que n'est pas le serveur, comme une machine GPU ou un hôte dans un autre réseau, construisez son image et exécutez-la là. La source s'exécute alors en mode construit, et ses tables, droits et lecteurs restent les mêmes.

**Construire l'image.**

- Enregistrez d'abord la source en mode dev, pour que son code soit lu et épinglé.
- Sous **Remote host** dans son formulaire, choisissez l'architecture (Linux x86-64 ou ARM64) et la destination de l'image : l'un des registres de conteneurs de votre organisation (**Admin → Container registries**), ou un téléchargement.
- Provisa assemble lui-même l'image, sur une base minimale, sans démon Docker : le code à son hachage épinglé, ses dépendances installées pour cette plateforme à partir de son fichier de verrouillage par vos registres de paquets, l'environnement d'exécution épinglé et le programme d'hôte distant. Rien dans l'image ne s'exécute pendant sa construction.
- L'étiquette de l'image porte le hachage du code et la version de Provisa, et ses libellés nomment l'environnement d'exécution, le hachage du code et les exports.

**L'exécuter.** Le formulaire montre un service compose pour l'image. Chargez d'abord une image téléchargée avec `docker load -i <file>`. Le conteneur écoute sur 7443 et garde son identité sur son volume. Vous choisissez le port de l'hôte avec `PROVISA_HOST_PORT` ; le service ne démarre pas sans lui.

```yaml
services:
  provisa-code-rates:
    image: ghcr.io/example/provisa-code-rates:3f9a1c2e7b40-0.1.0
    restart: unless-stopped
    ports:
      - "${PROVISA_HOST_PORT:?set PROVISA_HOST_PORT to a free port on this host}:7443"
    volumes:
      - provisa-code-rates-state:/var/lib/provisa
      - provisa-code-rates-spill:/var/lib/provisa-spill
volumes:
  provisa-code-rates-state: {}
  # Size this volume to codesource.duckdb_spill_cap_mb with the platform's quota
  # (Kubernetes ephemeral-storage or an emptyDir sizeLimit, an xfs project quota, or a
  # volume driver's size option). Without a quota the disk the image spills to is not
  # bounded.
  provisa-code-rates-spill: {}
```

Au premier démarrage, le conteneur imprime dans son journal une ligne qui commence par `pairing code:`.

**Sa mémoire et son disque.** Le conteneur répond à chaque instruction avec un DuckDB embarqué, borné par trois réglages : `codesource.duckdb_memory_mb`, `codesource.duckdb_threads` et `codesource.duckdb_spill_cap_mb`. Provisa les donne au conteneur à l'appairage et à chaque appel, et le conteneur garde les derniers sur son volume d'état, donc il est de nouveau borné après un redémarrage. Une instruction qui a besoin de plus de mémoire déborde sur le volume de débordement. Le plafond ne tient que si vous dimensionnez ce volume en conséquence avec le quota de votre plateforme. Une instruction qui remplit le volume est refusée, et le refus nomme `codesource.duckdb_spill_cap_mb`. Une source en mode dev exécute ses instructions dans le DuckDB propre de Provisa, sous la même mémoire et les mêmes threads, et déborde dans le répertoire de données sans borne.

**Le connecter.**

- Dans le formulaire, saisissez l'hôte auquel Provisa atteint le conteneur, le port que vous avez publié et le code d'appairage. Sur un réseau Docker partagé ou dans Kubernetes, saisissez le nom du conteneur ou du Service et 7443, sans rien publier.
- Provisa s'apparie avec le conteneur par TLS mutuel. Le code sert une fois ; ensuite chaque côté n'accepte que l'autre.
- Provisa vérifie que le conteneur exécute le code de la source et propose ses exports, puis fait passer la source en mode construit.
- Chaque processus Provisa garde ses propres 8 connexions à l'hôte, une pour chaque appel qu'il exécute à la fois, et recompose si l'hôte cesse de répondre. Tant qu'il ne répond pas, les lectures des tables de la source échouent et nomment l'hôte.

**Si le code change.**

- Un conteneur qui revient en exécutant un autre code est refusé tant qu'un steward n'a pas examiné le code et ne l'a pas épinglé de nouveau depuis le formulaire.
- Pour changer le code lui-même, repassez la source en dev, enregistrez le nouveau code et construisez de nouveau.

### Les services de Provisa {: #provisas-services }

Votre code peut importer un module que Provisa fournit toujours sur le serveur : `provisa_services` en Python et Go, `@provisa/services` en Node.js, Bun et Deno. Rien n'est à installer, et il n'est sur aucun registre de paquets. Hors de Provisa, il n'existe pas, donc vos tests le simulent.

```python
import provisa_services as ps

region = ps.settings.get("region")
rates = ps.cache.get("rates") or fetch_rates()
ps.cache.set("rates", rates, ttl=3600)
```

```typescript
import { settings, cache } from "@provisa/services";

const region = await settings.get("region");
const rates = (await cache.get("rates")) ?? (await fetchRates());
await cache.set("rates", rates, 3600);
```

```go
import ps "provisa_services"

func Rates(ctx context.Context, in RatesInputs) ([]Rate, error) {
	region, err := ps.Settings.Get(ctx, "region")
	if err != nil {
		return nil, err
	}
	cached, err := ps.Cache.Get(ctx, "rates")
	// ...
	err = ps.Cache.Set(ctx, "rates", rates, 3600)
	// ...
}
```

En Go, les appels ont les mêmes noms, en majuscule initiale (`ps.Cache.Set`, `ps.HTTP.Get`, `ps.LLM.BaseURL`, `ps.DQ.Dataset`, `ps.Log`, `ps.Audit`), et chacun renvoie une `error` en dernier. Tout appel sauf `ps.LLM.BaseURL` prend d'abord un `context.Context` : donnez à votre fonction un `context.Context` en tête et passez celui-là, car c'est lui qui relie l'appel à la requête que sert votre code. Votre `go.mod` n'a pas besoin de nommer le module. Pour compiler hors de Provisa, pointez-le vers votre propre simulacre avec un `replace provisa_services => ./mock` ; sur le serveur, le module de Provisa prend sa place.

| Appel | Ce qu'il fait |
|---|---|
| `secrets.get(name)` | L'un des secrets déclarés de la source, lu maintenant dans le coffre-fort. Voir [Secrets](#secrets). |
| `settings.get(name, default)`, `settings.all()` | Les réglages de la source, depuis **Settings** dans son formulaire, qu'un steward peut changer sans changer le code. Un réglage manquant sans valeur par défaut lève une erreur. |
| `cache.get(key, default)`, `cache.set(key, value, ttl)`, `cache.delete(key)` | Le cache propre de la source, partagé par tous ses workers. Une valeur est tout ce que JSON peut contenir, jusqu'à 1 Mo, conservée `ttl` secondes ou jusqu'à son remplacement. |
| `vectors.upsert(items, model)`, `vectors.search(query, k, model)`, `vectors.embed(texts, model)`, `vectors.delete(ids)` | La collection de vecteurs propre de la source, pour ses propres données de référence. Un élément a un `id` et un `text` ou un `vector` ; un texte est plongé par l'un des modèles vectoriels de votre organisation. Elle ne peut pas chercher dans vos tables gouvernées, dont les données n'atteignent le code que comme paramètres. |
| `http.get(url)`, `http.post(url, ...)` | Une récupération que Provisa fait pour le code, par le proxy sortant et les autorités de certification du déploiement. L'hôte doit figurer sur la liste d'autorisation de sortie, et chaque récupération est enregistrée dans la piste d'audit. |
| `llm.chat(model, messages)`, `llm.embeddings(model, input)`, `llm.base_url()` (`llm.baseUrl()` en JavaScript) | Le service LLM de Provisa. Voir [Appeler un modèle](#calling-a-model). |
| `dq.dataset(name)`, `dq.product(id)` | La qualité des données d'un jeu de données (`domain.table` ou son identifiant de table) ou d'un produit de données, telle que le domaine meta la montre au rôle de la requête que sert votre code. Pour un jeu de données : les tables de vérificateur qui le scannent, chacune avec sa description, son contrat, son produit assigné et sa dernière exécution (son résultat, son heure et ses contrôles en échec), et ses profils avec la dernière exécution de chacun. Pour un produit : ses promesses, ses attentes, ses contrôles partenaires et ses orphelins. |
| `log(message, level, fields)`, `metric(name, value, kind, attributes)` | Une ligne de journal, et un point de métrique nommé `code_source.<name>`, rattachés à la requête que sert votre code. |

- Un appel que le service refuse lève une `ServiceError` qui nomme le service et dit pourquoi.
- Les services répondent au code qui s'exécute sur le serveur Provisa. Sur un hôte distant, chaque appel lève une erreur.

#### Secrets {: #secrets }

Une clé pour une API payante a sa place dans le coffre-fort de votre organisation, pas dans le code.

- Sous **Secrets** dans le formulaire de la source, choisissez les secrets de l'organisation que le code peut lire. Dans un fichier de configuration, listez-les dans le mapping de la source :

    ```yaml
    mapping:
      secrets: [openrouter]
    ```

- Un nom seul est le secret d'organisation de ce nom. Pour lire plutôt une variable d'environnement du déploiement, donnez la référence : `secrets: {openrouter: "${env:OPENROUTER_API_KEY}"}`.
- La liste renvoie au coffre-fort et ne copie jamais de valeur, donc une configuration qui nomme un secret que personne n'a encore stocké se charge quand même.

Votre code lit un secret avec `secrets.get(name)`, ou directement depuis `$PROVISA_SERVICES/secrets/<name>` :

```python
import os, urllib.request
key = urllib.request.urlopen(f"{os.environ['PROVISA_SERVICES']}/secrets/openrouter").read().decode()
```

```typescript
const key = await (await fetch(`${process.env.PROVISA_SERVICES}/secrets/openrouter`)).text();
```

- `PROVISA_SERVICES` est l'unique variable d'environnement que reçoit votre code. La requête passe par le même proxy de sortie que le reste de son trafic, et le proxy y répond lui-même ; rien d'autre de Provisa n'est atteignable ainsi.
- L'adresse porte un jeton que seul le worker de cette source détient. Elle ne lit que les noms que la source liste, et cesse de fonctionner quand le worker s'arrête.
- Chaque lecture résout le secret dans le coffre-fort à ce moment, donc un secret renouvelé prend effet à la lecture suivante.
- Un nom que la source ne liste pas est refusé, de même qu'un secret qui ne peut pas être résolu. Le refus nomme le secret, jamais sa valeur.
- Chaque lecture est enregistrée dans la piste d'audit de l'organisation avec la source, le nom et l'heure. Aucune valeur n'est jamais écrite dans un journal.
- L'hôte où se trouve l'API doit quand même figurer sur la liste d'autorisation de sortie.

#### Appeler un modèle {: #calling-a-model }

Votre code peut appeler un modèle de langage par Provisa au lieu de détenir une clé de fournisseur. `$PROVISA_SERVICES/llm/v1` est un point de terminaison compatible OpenAI, donc tout SDK OpenAI fonctionne avec son URL de base pointée là. L'adresse est l'identifiant, donc la clé que demande le SDK peut être n'importe quel texte.

```python
import os
from openai import OpenAI

client = OpenAI(base_url=f"{os.environ['PROVISA_SERVICES']}/llm/v1", api_key="unused")
reply = client.chat.completions.create(
    model="provisa:sql_generation",
    messages=[{"role": "user", "content": "Summarise this account's last quarter."}],
)
```

```typescript
import OpenAI from "openai";

const client = new OpenAI({ baseURL: `${process.env.PROVISA_SERVICES}/llm/v1`, apiKey: "unused" });
const reply = await client.chat.completions.create({
  model: "provisa:sql_generation",
  messages: [{ role: "user", content: "Summarise this account's last quarter." }],
});
```

- **Par rôle.** Nommez un modèle `provisa:<role>` et vous obtenez celui que votre organisation affecte à ce rôle sous **Admin → AI Models** ; il suit ce choix quand un administrateur le change. Vous pouvez aussi nommer directement un modèle quand un rôle le lui affecte.
- **Embeddings.** `$PROVISA_SERVICES/llm/v1/embeddings` accepte n'importe lequel des modèles vectoriels de votre organisation.
- Tout autre modèle est refusé.
- L'appel sort par les fournisseurs, points de terminaison et clés propres de votre organisation, et ce qu'il envoie passe d'abord par les règles de masquage de Provisa.
- Le streaming n'est pas proposé. Envoyez `stream: false`, ce qui est la valeur par défaut.

## Garde-fous {: #safeguards }

### Le sandbox {: #the-sandbox }

- Votre code s'exécute dans son propre processus worker, dans un sandbox. Il ne peut lire que son propre code installé et rien d'autre sur le disque.
- Il ne peut atteindre que les hôtes de la liste d'autorisation de sortie du déploiement, par un proxy que Provisa exécute, et jamais les ports de Provisa.
- Un hôte qui ne peut pas fournir le sandbox refuse de démarrer le worker et nomme ce qui manque ; le code ne s'exécute jamais sans confinement. Sous Windows, les sources de code sont refusées.
- Sur un hôte distant, la politique réseau du conteneur est la frontière de sortie du code. La liste d'autorisation de sortie du serveur s'applique au mode dev.

### Refus {: #refusals }

Chacun de ces cas est refusé, avant l'exécution de votre code quand c'est possible :

- Une balise inconnue ou un type que Provisa ne peut pas faire correspondre, chaque problème d'une fonction à la fois.
- Une lecture qui omet un paramètre obligatoire.
- Une fonction `@table` ou `@stream` dont les paramètres ne sont pas `(inputs, context)`, et une déclaration `@loader` qu'elle ne peut pas prendre.
- Une écriture vers une table de code sans commande liée, une mise à jour ou une suppression d'une table sans clé primaire, et deux commandes qui conviennent à une même opération sans balise entre elles.
- Un paquet avec des dépendances et sans fichier de verrouillage.
- Un répertoire de serveur hors de ceux qui sont autorisés, ou sur un serveur de plusieurs organisations.
- Un hôte distant qui exécute un autre code que celui auquel la source est épinglée.
- Un secret que la source ne liste pas, un modèle qui n'est pas autorisé, un appel de service auquel le service ne répond pas.

### Mesure et plafonds {: #metering }

- Chaque appel de modèle est enregistré pour la source, avec le modèle, ses jetons et son coût selon l'entrée du modèle dans **Polly model prices**, et écrit dans la piste d'audit de l'organisation.
- Pour limiter ce qu'une source dépense, définissez **LLM monthly cap** dans son formulaire, en USD. Dans un fichier de configuration, cela va dans le mapping :

    ```yaml
    mapping:
      llm: {cap_usd: 20}
    ```

- Une source avec un plafond ne peut appeler que des modèles qui ont un prix à cet endroit.
- Quand sa dépense du mois (UTC) atteint le plafond, ses appels sont refusés jusqu'au changement de mois. Les appels déjà en cours quand le plafond est atteint se terminent quand même, donc le mois peut finir légèrement au-dessus du plafond.

### Gouvernance des résultats {: #governance }

- Les lignes de votre fonction sont vérifiées contre les colonnes de la table.
- La visibilité, les masques et les règles de ligne s'appliquent ensuite à elles pour chaque lecteur, comme pour toute table.
- Votre code ne voit les données d'une table gouvernée que comme les paramètres qu'une lecture lui donne.

### Traçage {: #tracing }

- Chaque appel à votre code est tracé comme partie de la requête qui l'a déclenché : la fonction, son genre, combien d'arguments elle a reçus (jamais leurs valeurs), les lignes et lots qu'elle a renvoyés, sa durée et le CPU du worker.
- Chaque appel de service est tracé de la même façon.
- Au niveau de détail normal de la trace, ces faits sont sur le span de la requête ; au niveau debug, chaque appel est un span à part.
- Si votre code emploie OpenTelemetry, ses spans rejoignent la même trace.

## Référence des langages {: #language-reference }

La référence de chaque langage liste chaque annotation, décorateur, macro et type que ses resolvers peuvent employer, avec un exemple.

### Référence Python {: #python-reference }

Un resolver Python est un module dont les fonctions portent des balises de docstring. N'importez rien de Provisa sauf si vous voulez le contexte de lecture, `TableRef` ou le SDK facultatif.

#### Balises {: #tags }

Écrivez chaque balise sur sa propre ligne dans la docstring de la fonction, ou employez le décorateur `provisa_sdk`, qui ajoute la même ligne à la docstring pour vous.

**`@table`**

La fonction renvoie les lignes d'une table comme n'importe quel itérable : une liste, un générateur ou un itérable asynchrone. Les colonnes viennent des champs du type de retour.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Region:
        code: str
        name: str


    def regions() -> list[Region]:
        """Sales regions.

        @table
        """
        return [Region(code="emea", name="Europe, Middle East and Africa")]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Region:
        code: str
        name: str


    @table
    def regions() -> list[Region]:
        """Sales regions."""
        return [Region(code="emea", name="Europe, Middle East and Africa")]
    ```

**`@table tags=a,b,c`**

Une `@table` dont la table est enregistrée avec les balises `a`, `b` et `c` (voir [Balises sur une table](#table-tags)).

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran.

        @table tags=technical
        """
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    @table(tags=["technical"])
    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran."""
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

**`@loader` / `@loader N`**

Marque une fonction `@table` comme chargeur par lots. Provisa l'appelle une fois par lot de clés de jointure et passe les clés dans le contexte de lecture. Avec `@loader N`, chaque lot compte au plus `N` clés.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None


    @dataclass
    class Score:
        customer_id: str
        score: float


    def churn_score(inputs: ScoreInputs, context: ReadContext) -> list[Score] | dict[str, list[Score]]:
        """@table
        @loader
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table
    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None


    @dataclass
    class Score:
        customer_id: str
        score: float


    @table(loader=True)   # or loader=50 for a batch of fifty
    def churn_score(inputs: ScoreInputs, context: ReadContext) -> list[Score] | dict[str, list[Score]]:
        ...
    ```

**`@stream`**

La fonction est un générateur. Chaque ligne est livrée au moment où elle est produite, sur les surfaces qui servent des abonnements.

=== "Docstring"

    ```python
    from collections.abc import Iterator
    from dataclasses import dataclass


    @dataclass
    class AuditInputs:
        actor: str | None = None


    @dataclass
    class AuditEvent:
        actor: str
        action: str


    def audit_events(inputs: AuditInputs) -> Iterator[AuditEvent]:
        """@stream"""
        for event in tail_log():
            yield event
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Stream, stream


    @dataclass
    class AuditInputs:
        actor: str | None = None


    @dataclass
    class AuditEvent:
        actor: str
        action: str


    @stream
    def audit_events(inputs: AuditInputs) -> Stream[AuditEvent]:
        for event in tail_log():
            yield event
    ```

**`@command`**

La fonction s'exécute comme une mutation.

=== "Docstring"

    ```python
    def cancel_order(order_id: int) -> bool:
        """@command"""
        return api.cancel(order_id)
    ```

=== "SDK"

    ```python
    from provisa_sdk import command


    @command
    def cancel_order(order_id: int) -> bool:
        return api.cancel(order_id)
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

Lie une commande à un genre d'écriture SQL sur `TABLE`. À employer quand deux commandes conviennent à la même signature d'écriture et que Provisa doit savoir laquelle est laquelle.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        order_id: int
        amount: float


    def add_orders(rows: list[Order]) -> int:
        """@command
        @insert orders
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        order_id: int
        amount: float


    @command(insert="orders")
    def add_orders(rows: list[Order]) -> int:
        ...
    ```

**`@query`**

Une commande dont le genre est `query`. Employée pour les resolvers de code et pour les commandes qui renvoient des lignes.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Match:
        store_id: str
        region_id: str


    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        """@query"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Match:
        store_id: str
        region_id: str


    @query
    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        ...
    ```

**`@columns`**

Une transformation de colonnes par lot. Chaque paramètre est une colonne d'entrée (une liste de valeurs dans l'ordre des lignes), et la fonction renvoie un objet résultat par ligne d'entrée.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Address:
        street: str
        city: str


    def parse_address(raw: list[str]) -> list[Address]:
        """@columns"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Batch, Results, columns


    @dataclass
    class Address:
        street: str
        city: str


    @columns
    def parse_address(raw: Batch[str]) -> Results[Address]:
        ...
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

Marque la fonction qui maintient fraîche de façon incrémentale la table déposée d'un resolver de code. Chaque argument va sur sa propre ligne de balise.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Changed:
        store_id: str
        region_id: str
        removed: bool
        seq: int


    def store_region_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``.

        @change table=store_regions
        @change key=store_id,region_id
        @change removed=removed
        @change cursor=seq
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import change
    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Changed:
        store_id: str
        region_id: str
        removed: bool
        seq: int


    @change(table="store_regions", key=["store_id", "region_id"], removed="removed", cursor="seq")
    def store_region_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``."""
        ...
    ```

**`@on-start`**

Appelée une fois au démarrage du code. Ne prend rien, ou une table de correspondance des valeurs de configuration de la source.

=== "Docstring"

    ```python
    def setup(values: dict) -> None:
        """@on-start"""
        ...
    ```

=== "SDK"

    ```python
    from provisa_sdk import on_start


    @on_start
    def setup(values: dict) -> None:
        ...
    ```

**`@on-stop`**

Appelée une fois à l'arrêt du code. Ne prend rien.

=== "Docstring"

    ```python
    def teardown() -> None:
        """@on-stop"""
        ...
    ```

=== "SDK"

    ```python
    from provisa_sdk import on_stop


    @on_stop
    def teardown() -> None:
        ...
    ```

**`@health`**

Renvoie l'état du code sous forme de texte. Appelée périodiquement pour vérifier le worker.

=== "Docstring"

    ```python
    def status() -> str:
        """@health"""
        return "ok"
    ```

=== "SDK"

    ```python
    from provisa_sdk import health


    @health
    def status() -> str:
        return "ok"
    ```

**`@requires NAME` / `@requires NAME:secret`**

Déclare une valeur de configuration dont le code a besoin. Celui qui ajoute la source la renseigne. Empilez-en une par valeur. Avec `:secret`, la valeur est traitée comme un identifiant et n'est jamais affichée dans l'interface.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Inputs:
        account: str


    @dataclass
    class Row:
        account: str
        balance: float


    def fetch(inputs: Inputs) -> list[Row]:
        """@table
        @requires REGION
        @requires API_KEY:secret
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import requires, table


    @dataclass
    class Inputs:
        account: str


    @dataclass
    class Row:
        account: str
        balance: float


    @requires("API_KEY", secret=True)
    @requires("REGION")
    @table
    def fetch(inputs: Inputs) -> list[Row]:
        ...
    ```

**`@discover`**

Une fonction unique dont la valeur de retour, un `provisa_services.Discovered`, génère des tables, des requêtes et des commandes à la lecture. Les éléments générés partagent une fonction de traitement par genre.

Le SDK n'a pas de décorateur `@discover` : écrivez-le dans la docstring. `@discover` n'existe qu'en Python.

```python
from provisa_services import Discovered


def discover_feeds() -> Discovered:
    """@discover"""
    ...
```

#### Types de paramètres {: #parameter-types }

| Paramètre | Type | Remarques |
|---|---|---|
| Entrées | Dataclass, `TypedDict`, `NamedTuple`, modèle Pydantic, ou toute classe à champs annotés | Chaque champ est un paramètre de table. Un champ sans valeur par défaut est obligatoire. |
| Contexte de lecture | `provisa_services.ReadContext` | Porte `filters`, `order_by`, `limit`, `columns` et `keys`. |
| Argument de table | `provisa_services.TableRef[Row]` | Pour `@command` et `@query` seulement. Les champs du type de ligne déclarent les colonnes d'entrée. |

#### Types de colonne {: #column-types }

| Type Python | Type de colonne |
|---|---|
| `str` | text |
| `int` | bigint |
| `float` | double |
| `decimal.Decimal` | numeric |
| `datetime.datetime` | timestamp |
| `datetime.date` | date |
| `bool` | boolean |
| `Any` (un seul champ seulement) | json |

#### Alias de types de résultat {: #result-type-aliases }

Ils viennent de `provisa_sdk` ; chacun est un alias de son équivalent Python standard.

| Alias | Se développe en | Usage |
|---|---|---|
| `Rows[R]` | `Iterable[R]` | Type de retour de `@table` |
| `AsyncRows[R]` | `AsyncIterable[R]` | Type de retour asynchrone de `@table` |
| `Stream[R]` | `Iterator[R]` | Type de retour de `@stream` |
| `AsyncStream[R]` | `AsyncIterator[R]` | Type de retour asynchrone de `@stream` |
| `Batch[T]` | `list[T]` | Type de paramètre de `@columns` |
| `Results[R]` | `list[R]` | Type de retour de `@columns` |

---

### Référence Node {: #node-reference }

Un resolver Node est un bundle TypeScript. Les balises vont dans des commentaires JSDoc ; les types viennent de TypeScript. Le paquet facultatif `@provisa/sdk` enveloppe chaque fonction d'un type de marque, de sorte que votre vérificateur de types peut la tenir aux règles de sa balise avant que Provisa ne lise le code.

#### Balises {: #tags_1 }

**`@table`**

=== "JSDoc"

    ```typescript
    export interface Region {
      code: string;
      name: string;
    }

    /** Sales regions.
     * @table
     */
    export async function regions(): Promise<Region[]> {
      return [{ code: "emea", name: "Europe, Middle East and Africa" }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Region {
      code: string;
      name: string;
    }

    /** Sales regions. */
    export const regions = table(async function regions(): Promise<Region[]> {
      return [{ code: "emea", name: "Europe, Middle East and Africa" }];
    });
    ```

**`@loader` / `@loader N`**

=== "JSDoc"

    ```typescript
    import type { ReadContext } from "@provisa/services";

    export interface ScoreInputs {
      customer_id?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch.
     * @table
     * @loader
     */
    export async function churnScore(
      inputs: ScoreInputs,
      context: ReadContext,
    ): Promise<Score[] | Record<string, Score[]>> {
      const keys = context.keys ?? { "": { customer_id: inputs.customer_id } };
      const out: Record<string, Score[]> = {};
      for (const [h, key] of Object.entries(keys)) {
        out[h] = [{ customer_id: String(key.customer_id), score: 0.5 }];
      }
      return context.keys ? out : out[""];
    }
    ```

=== "SDK"

    ```typescript
    import { table, type ReadContext } from "@provisa/sdk";

    export interface ScoreInputs {
      customer_id?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch. */
    export const churnScore = table(
      async function churnScore(
        inputs: ScoreInputs,
        context: ReadContext,
      ): Promise<Score[] | Record<string, Score[]>> {
        const keys = context.keys ?? { "": { customer_id: inputs.customer_id } };
        const out: Record<string, Score[]> = {};
        for (const [h, key] of Object.entries(keys)) {
          out[h] = [{ customer_id: String(key.customer_id), score: 0.5 }];
        }
        return context.keys ? out : out[""];
      },
      { loader: true },
    );
    ```

`{ loader: 50 }` équivaut à `@loader 50`.

**`@stream`**

La fonction est un générateur asynchrone.

=== "JSDoc"

    ```typescript
    export interface AuditInputs {
      user?: string;
    }

    export interface AuditEvent {
      user: string;
      action: string;
    }

    /** Audit events as they happen.
     * @stream
     */
    export async function* auditEvents(inputs: AuditInputs): AsyncGenerator<AuditEvent> {
      yield { user: inputs.user ?? "admin", action: "login" };
    }
    ```

=== "SDK"

    ```typescript
    import { stream } from "@provisa/sdk";

    export interface AuditInputs {
      user?: string;
    }

    export interface AuditEvent {
      user: string;
      action: string;
    }

    /** Audit events as they happen. */
    export const auditEvents = stream(async function* auditEvents(
      inputs: AuditInputs,
    ): AsyncGenerator<AuditEvent> {
      yield { user: inputs.user ?? "admin", action: "login" };
    });
    ```

**`@command`**

=== "JSDoc"

    ```typescript
    /** Cancels an order.
     * @command
     */
    export async function cancelOrder(orderId: number): Promise<boolean> {
      return orderId > 0;
    }
    ```

=== "SDK"

    ```typescript
    import { command } from "@provisa/sdk";

    /** Cancels an order. */
    export const cancelOrder = command(async function cancelOrder(orderId: number): Promise<boolean> {
      return orderId > 0;
    });
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

=== "JSDoc"

    ```typescript
    export interface Order {
      id: number;
      status: string;
    }

    /** Adds orders.
     * @command
     * @insert orders
     */
    export async function addOrders(rows: Order[]): Promise<number> {
      return rows.length;
    }
    ```

=== "SDK"

    ```typescript
    import { command } from "@provisa/sdk";

    export interface Order {
      id: number;
      status: string;
    }

    /** Adds orders. */
    export const addOrders = command(
      async function addOrders(rows: Order[]): Promise<number> {
        return rows.length;
      },
      { insert: "orders" },
    );
    ```

**`@query`**

=== "JSDoc"

    ```typescript
    import type { TableRef } from "@provisa/services";

    export interface Store {
      id: number;
      region: string;
    }

    export interface Match {
      store_id: number;
      region: string;
    }

    /** The stores in one region.
     * @query
     */
    export async function storesInRegion(stores: TableRef<Store>, region: string): Promise<Match[]> {
      return [{ store_id: stores.columns.length, region }];
    }
    ```

=== "SDK"

    ```typescript
    import { query, type TableRef } from "@provisa/sdk";

    export interface Store {
      id: number;
      region: string;
    }

    export interface Match {
      store_id: number;
      region: string;
    }

    /** The stores in one region. */
    export const storesInRegion = query(async function storesInRegion(
      stores: TableRef<Store>,
      region: string,
    ): Promise<Match[]> {
      return [{ store_id: stores.columns.length, region }];
    });
    ```

**`@columns`**

=== "JSDoc"

    ```typescript
    export interface Address {
      street: string;
      city: string;
    }

    /** Splits a raw address.
     * @columns
     */
    export async function parseAddress(raw: string[]): Promise<Address[]> {
      return raw.map((r) => ({ street: r.split(",")[0], city: r.split(",")[1] ?? "" }));
    }
    ```

=== "SDK"

    ```typescript
    import { columns } from "@provisa/sdk";

    export interface Address {
      street: string;
      city: string;
    }

    /** Splits a raw address. */
    export const parseAddress = columns(async function parseAddress(raw: string[]): Promise<Address[]> {
      return raw.map((r) => ({ street: r.split(",")[0], city: r.split(",")[1] ?? "" }));
    });
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

Écrivez chaque ligne dans le commentaire JSDoc. Pas d'enveloppe SDK.

```typescript
import type { TableRef } from "@provisa/services";

export interface Store {
  id: number;
}

export interface Region {
  code: string;
}

export interface Changed {
  store_id: number;
  region_id: string;
  removed: boolean;
  seq: number;
}

/** Store-region matches changed since `since`.
 * @change table=store_regions
 * @change key=store_id,region_id
 * @change removed=removed
 * @change cursor=seq
 */
export async function storeRegionChanges(
  stores: TableRef<Store>,
  regions: TableRef<Region>,
  since?: number,
): Promise<Changed[]> {
  return [];
}
```

**`@on-start`**

La fonction ne prend rien, ou les valeurs de configuration : les valeurs que nomment ses balises `@requires`.

=== "JSDoc"

    ```typescript
    /** Connects.
     * @on-start
     */
    export async function setup(values: Record<string, string>): Promise<void> {}
    ```

=== "SDK"

    ```typescript
    import { onStart } from "@provisa/sdk";

    /** Connects. */
    export const setup = onStart(async function setup(values: Record<string, string>): Promise<void> {});
    ```

**`@on-stop`**

=== "JSDoc"

    ```typescript
    /** Disconnects.
     * @on-stop
     */
    export async function teardown(): Promise<void> {}
    ```

=== "SDK"

    ```typescript
    import { onStop } from "@provisa/sdk";

    /** Disconnects. */
    export const teardown = onStop(async function teardown(): Promise<void> {});
    ```

**`@health`**

=== "JSDoc"

    ```typescript
    /** Returns the code's status.
     * @health
     */
    export function status(): string {
      return "ok";
    }
    ```

=== "SDK"

    ```typescript
    import { health } from "@provisa/sdk";

    /** Returns the code's status. */
    export const status = health(function status(): string {
      return "ok";
    });
    ```

**`@requires NAME` / `@requires NAME:secret`**

=== "JSDoc"

    ```typescript
    export interface Inputs {
      account: string;
    }

    export interface Row {
      account: string;
      balance: number;
    }

    /** Balances.
     * @table
     * @requires REGION
     * @requires API_KEY:secret
     */
    export async function balances(inputs: Inputs): Promise<Row[]> {
      return [{ account: inputs.account, balance: 0 }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Inputs {
      account: string;
    }

    export interface Row {
      account: string;
      balance: number;
    }

    /** Balances. */
    export const balances = table(
      async function balances(inputs: Inputs): Promise<Row[]> {
        return [{ account: inputs.account, balance: 0 }];
      },
      { requires: ["REGION", "API_KEY:secret"] },
    );
    ```

**`@discover`**

Node lit toutes les balises que lit Python sauf `@discover`, qui n'est lu que depuis une source de code Python.

#### Types de paramètres {: #parameter-types_1 }

| Paramètre | Type | Remarques |
|---|---|---|
| Entrées | Toute interface ou alias de type TypeScript | Chaque propriété est un paramètre de table. Une propriété facultative (`?`) ou avec une valeur par défaut peut être omise. |
| Contexte de lecture | `ReadContext` de `@provisa/services` | Porte `filters`, `order_by`, `limit`, `columns` et `keys`. |
| Argument de table | `TableRef<Row>` de `@provisa/services` | Pour `@command` et `@query` seulement. |

#### Alias de types de colonne {: #column-type-aliases }

Ils viennent de `@provisa/sdk` ; chacun est un alias de son équivalent TypeScript.

| Alias | Type TypeScript | Type de colonne |
|---|---|---|
| `Text` | `string` | text |
| `Double` | `number` | double |
| `BigInt` | `bigint` | bigint |
| `Boolean` | `boolean` | boolean |
| `Timestamp` | `Date` | timestamp |
| `Json` | `unknown` | json |

#### Alias de types de résultat {: #result-type-aliases_1 }

| Alias | Se développe en | Usage |
|---|---|---|
| `Rows<R>` | `Iterable<R>` | Type de retour de `@table` |
| `AsyncRows<R>` | `AsyncIterable<R>` | Type de retour asynchrone de `@table` |
| `Batch<T>` | `T[]` | Type de paramètre de `@columns` |

---

### Référence Go {: #go-reference }

Un resolver Go est un paquet. Les balises vont dans le commentaire de documentation ; les types viennent de la signature de la fonction. Les fonctions exportées de premier niveau sont proposées ; les méthodes et les fonctions non exportées ne le sont pas. Le module facultatif `provisa.dev/sdk/go` enregistre les fonctions avec leurs balises pour que le compilateur vérifie les signatures à la construction.

Une fonction qui prend un `provisa_services.ReadContext` (ou le `provisa.ReadContext` du SDK) après sa structure d'entrées reçoit le contexte de lecture. Go ne propose pas `@discover`.

#### Balises {: #tags_2 }

**`@table`**

Une fonction `@table` prend d'abord un `context.Context` facultatif, puis sa structure d'entrées et son contexte de lecture, chacun omis ou non ; elle renvoie `[]T`, `([]T, error)`, `iter.Seq[T]` ou `iter.Seq2[T, error]`.

=== "Commentaire de documentation"

    ```go
    package scoring

    import "context"

    type Risk struct {
    	Score float64 `json:"score"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    //
    // @table
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82}}, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Risk struct {
    	Score float64 `json:"score"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82}}, nil
    }

    var _ = provisa.Table[RiskInputs, Risk](ChurnRisk)
    ```

**`@table tags=a,b,c`**

Une `@table` dont la table est enregistrée avec les balises `a`, `b` et `c` (voir [Balises sur une table](#table-tags)).

=== "Commentaire de documentation"

    ```go
    package audit

    type AuditRow struct {
    	LoadID string `json:"load_id"`
    	Rows   int64  `json:"rows"`
    }

    // LoadAudit is each load the pipeline ran.
    //
    // @table tags=technical
    func LoadAudit() []AuditRow {
    	return []AuditRow{{LoadID: "2026-12-01", Rows: 1200}}
    }
    ```

=== "SDK"

    ```go
    package audit

    import provisa "provisa.dev/sdk/go"

    type AuditRow struct {
    	LoadID string `json:"load_id"`
    	Rows   int64  `json:"rows"`
    }

    // LoadAudit is each load the pipeline ran.
    func LoadAudit() []AuditRow {
    	return []AuditRow{{LoadID: "2026-12-01", Rows: 1200}}
    }

    var _ = provisa.Table[provisa.NoInputs, AuditRow](LoadAudit, provisa.Tags("technical"))
    ```

**`@loader` / `@loader N`**

Un `@loader` est une `@table` qui prend le contexte de lecture, dont les `Keys` sont les clés de la jointure, le hachage de chaque clé vers ses entrées. Il renvoie `map[string][]T`, chaque hachage vers les lignes de cette clé. Avec `@loader N`, chaque lot compte au plus `N` clés.

=== "Commentaire de documentation"

    ```go
    package scoring

    import ps "provisa_services"

    type Score struct {
        CustomerID string  `json:"customer_id"`
        Score      float64 `json:"score"`
    }

    type ScoreInputs struct {
        CustomerID *string `json:"customer_id"`
    }

    // ChurnScore scores every key of a batch at once.
    //
    // @table
    // @loader
    func ChurnScore(in ScoreInputs, read ps.ReadContext) (map[string][]Score, error) {
        out := map[string][]Score{}
        for hash, key := range read.Keys {
            id, _ := key["customer_id"].(string)
            out[hash] = []Score{{CustomerID: id, Score: 0.5}}
        }
        return out, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import provisa "provisa.dev/sdk/go"

    type Score struct {
        CustomerID string  `json:"customer_id"`
        Score      float64 `json:"score"`
    }

    type ScoreInputs struct {
        CustomerID *string `json:"customer_id"`
    }

    // ChurnScore scores every key of a batch at once.
    func ChurnScore(in ScoreInputs, read provisa.ReadContext) (map[string][]Score, error) {
        out := map[string][]Score{}
        for hash, key := range read.Keys {
            id, _ := key["customer_id"].(string)
            out[hash] = []Score{{CustomerID: id, Score: 0.5}}
        }
        return out, nil
    }

    var _ = provisa.Table[ScoreInputs, Score](ChurnScore, provisa.Loader()) // or provisa.Loader(50)
    ```

**`@stream`**

Une fonction `@stream` renvoie `iter.Seq2[T, error]`. Un élément produit avec une erreur non nulle termine le flux.

=== "Commentaire de documentation"

    ```go
    package audit

    import (
    	"context"
    	"iter"
    )

    type AuditEvent struct {
    	ID     int64  `json:"id"`
    	Action string `json:"action"`
    }

    type AuditInputs struct {
    	System string `json:"system"`
    }

    // AuditEvents streams audit events.
    //
    // @stream
    func AuditEvents(ctx context.Context, in AuditInputs) iter.Seq2[AuditEvent, error] {
    	return func(yield func(AuditEvent, error) bool) {
    		yield(AuditEvent{ID: 1, Action: "login"}, nil)
    	}
    }
    ```

=== "SDK"

    ```go
    package audit

    import (
    	"context"
    	"iter"

    	provisa "provisa.dev/sdk/go"
    )

    type AuditEvent struct {
    	ID     int64  `json:"id"`
    	Action string `json:"action"`
    }

    type AuditInputs struct {
    	System string `json:"system"`
    }

    // AuditEvents streams audit events.
    func AuditEvents(ctx context.Context, in AuditInputs) iter.Seq2[AuditEvent, error] {
    	return func(yield func(AuditEvent, error) bool) {
    		yield(AuditEvent{ID: 1, Action: "login"}, nil)
    	}
    }

    var _ = provisa.Stream[AuditInputs, AuditEvent](AuditEvents)
    ```

**`@command`**

=== "Commentaire de documentation"

    ```go
    package orders

    // CancelOrder cancels one order.
    //
    // @command
    func CancelOrder(orderID int) (bool, error) {
    	return true, nil
    }
    ```

=== "SDK"

    ```go
    package orders

    import provisa "provisa.dev/sdk/go"

    // CancelOrder cancels one order.
    func CancelOrder(orderID int) (bool, error) {
    	return true, nil
    }

    var _ = provisa.Command(CancelOrder)
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

`@update` et `@delete` s'écrivent de la même façon, avec `provisa.Update` et `provisa.Delete`.

=== "Commentaire de documentation"

    ```go
    package orders

    type Order struct {
    	ID    int64   `json:"id"`
    	Total float64 `json:"total"`
    }

    // AddOrders inserts orders.
    //
    // @command
    // @insert orders
    func AddOrders(rows []Order) (int, error) {
    	return len(rows), nil
    }
    ```

=== "SDK"

    ```go
    package orders

    import provisa "provisa.dev/sdk/go"

    type Order struct {
    	ID    int64   `json:"id"`
    	Total float64 `json:"total"`
    }

    // AddOrders inserts orders.
    func AddOrders(rows []Order) (int, error) {
    	return len(rows), nil
    }

    var _ = provisa.Command(AddOrders, provisa.Insert("orders"))
    ```

**`@query`**

=== "Commentaire de documentation"

    ```go
    package stores

    // TableRef is a governed table the function takes; Provisa knows it by its name.
    type TableRef[Row any] struct {
    	Ref string `json:"ref"`
    }

    type Store struct {
    	ID     int64  `json:"id"`
    	Region string `json:"region"`
    }

    type Region struct {
    	Code string `json:"code"`
    }

    type Match struct {
    	StoreID int64  `json:"store_id"`
    	Region  string `json:"region"`
    }

    // StoresInRegions matches stores to regions.
    //
    // @query
    func StoresInRegions(stores TableRef[Store], regions TableRef[Region]) ([]Match, error) {
    	return nil, nil
    }
    ```

=== "SDK"

    ```go
    package stores

    import provisa "provisa.dev/sdk/go"

    type Store struct {
    	ID     int64  `json:"id"`
    	Region string `json:"region"`
    }

    type Region struct {
    	Code string `json:"code"`
    }

    type Match struct {
    	StoreID int64  `json:"store_id"`
    	Region  string `json:"region"`
    }

    // StoresInRegions matches stores to regions.
    func StoresInRegions(stores provisa.TableRef[Store], regions provisa.TableRef[Region]) ([]Match, error) {
    	return nil, nil
    }

    var _ = provisa.Query(StoresInRegions)
    ```

**`@columns`**

=== "Commentaire de documentation"

    ```go
    package addresses

    import "strings"

    type Address struct {
    	Street string `json:"street"`
    	City   string `json:"city"`
    }

    // ParseAddress parses raw addresses.
    //
    // @columns
    func ParseAddress(raw []string) ([]Address, error) {
    	out := make([]Address, len(raw))
    	for i, line := range raw {
    		street, city, _ := strings.Cut(line, ",")
    		out[i] = Address{Street: street, City: strings.TrimSpace(city)}
    	}
    	return out, nil
    }
    ```

=== "SDK"

    ```go
    package addresses

    import (
    	"strings"

    	provisa "provisa.dev/sdk/go"
    )

    type Address struct {
    	Street string `json:"street"`
    	City   string `json:"city"`
    }

    // ParseAddress parses raw addresses.
    func ParseAddress(raw []string) ([]Address, error) {
    	out := make([]Address, len(raw))
    	for i, line := range raw {
    		street, city, _ := strings.Cut(line, ",")
    		out[i] = Address{Street: street, City: strings.TrimSpace(city)}
    	}
    	return out, nil
    }

    var _ = provisa.Columns(ParseAddress)
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

=== "Commentaire de documentation"

    ```go
    package stores

    // TableRef is a governed table the function takes; Provisa knows it by its name.
    type TableRef[Row any] struct {
    	Ref string `json:"ref"`
    }

    type Store struct {
    	ID int64 `json:"id"`
    }

    type Region struct {
    	ID int64 `json:"id"`
    }

    type Changed struct {
    	StoreID  int64 `json:"store_id"`
    	RegionID int64 `json:"region_id"`
    	Removed  bool  `json:"removed"`
    	Seq      int64 `json:"seq"`
    }

    // StoreRegionChanges returns matches changed since the cursor.
    //
    // @change table=store_regions
    // @change key=store_id,region_id
    // @change removed=removed
    // @change cursor=seq
    func StoreRegionChanges(stores TableRef[Store], regions TableRef[Region], since *int64) ([]Changed, error) {
    	return nil, nil
    }
    ```

=== "SDK"

    ```go
    package stores

    import provisa "provisa.dev/sdk/go"

    type Store struct {
    	ID int64 `json:"id"`
    }

    type Region struct {
    	ID int64 `json:"id"`
    }

    type Changed struct {
    	StoreID  int64 `json:"store_id"`
    	RegionID int64 `json:"region_id"`
    	Removed  bool  `json:"removed"`
    	Seq      int64 `json:"seq"`
    }

    // StoreRegionChanges returns matches changed since the cursor.
    func StoreRegionChanges(stores provisa.TableRef[Store], regions provisa.TableRef[Region], since *int64) ([]Changed, error) {
    	return nil, nil
    }

    var _ = provisa.Change(StoreRegionChanges, "store_regions", []string{"store_id", "region_id"}, "removed", "seq")
    ```

**`@on-start`**

=== "Commentaire de documentation"

    ```go
    package life

    import "context"

    var region string

    // Setup runs once on start.
    //
    // @on-start
    func Setup(ctx context.Context, values map[string]string) error {
    	region = values["region"]
    	return nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    var region string

    // Setup runs once on start.
    func Setup(ctx context.Context, values map[string]string) error {
    	region = values["region"]
    	return nil
    }

    var _ = provisa.OnStart(Setup)
    ```

**`@on-stop`**

=== "Commentaire de documentation"

    ```go
    package life

    import "context"

    // Teardown runs once on stop.
    //
    // @on-stop
    func Teardown(ctx context.Context) error {
    	return nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    // Teardown runs once on stop.
    func Teardown(ctx context.Context) error {
    	return nil
    }

    var _ = provisa.OnStop(Teardown)
    ```

**`@health`**

=== "Commentaire de documentation"

    ```go
    package life

    import "context"

    // Status returns the code's health.
    //
    // @health
    func Status(ctx context.Context) (string, error) {
    	return "ok", nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    // Status returns the code's health.
    func Status(ctx context.Context) (string, error) {
    	return "ok", nil
    }

    var _ = provisa.Health(Status)
    ```

**`@requires NAME` / `@requires NAME:secret`**

=== "Commentaire de documentation"

    ```go
    package feeds

    import "context"

    type Row struct {
    	ID int64 `json:"id"`
    }

    type Inputs struct {
    	AccountID string `json:"account_id"`
    }

    // Fetch fetches rows.
    //
    // @table
    // @requires REGION
    // @requires API_KEY:secret
    func Fetch(ctx context.Context, in Inputs) ([]Row, error) {
    	return []Row{{ID: 1}}, nil
    }
    ```

=== "SDK"

    ```go
    package feeds

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Row struct {
    	ID int64 `json:"id"`
    }

    type Inputs struct {
    	AccountID string `json:"account_id"`
    }

    // Fetch fetches rows.
    func Fetch(ctx context.Context, in Inputs) ([]Row, error) {
    	return []Row{{ID: 1}}, nil
    }

    var _ = provisa.Table[Inputs, Row](Fetch, provisa.Requires("REGION"), provisa.Requires("API_KEY", provisa.Secret))
    ```

**`@discover`**

Non proposé pour Go : `@discover` n'est lu que depuis une source de code Python, et une fonction Go qui en porte la balise est refusée par son nom.

#### Nommage des champs {: #field-naming }

Les champs sont nommés comme `encoding/json` les nomme : l'étiquette de structure `json`, ou le nom du champ Go quand il n'y en a pas. Un type `string` avec des constantes nommées est une énumération de ces valeurs. `time.Time` est un horodatage.

#### Alias de types de colonne {: #column-type-aliases_1 }

Ils viennent de `provisa.dev/sdk/go`.

| Alias | Type Go | Type de colonne |
|---|---|---|
| `Text` | `string` | text |
| `BigInt` | `int64` | bigint |
| `Double` | `float64` | double |
| `Boolean` | `bool` | boolean |
| `Timestamp` | `time.Time` | timestamp |
| `Json` | `any` | json |

#### Types spéciaux {: #special-types }

`provisa.NoInputs` tient lieu de `I` quand une fonction `Table` ou `Stream` ne prend aucune structure d'entrées. `provisa_services.ReadContext`, ou `provisa.ReadContext` dans une écriture SDK, est le contexte de lecture. `provisa.TableRef[Row]` est le type d'un argument de table gouvernée ; une source à commentaires de documentation déclare à la place son propre type générique `TableRef`, que Provisa connaît aussi par son nom.

---

### Référence Rust {: #rust-reference }

Un resolver Rust est une crate de bibliothèque. Les balises vont dans des commentaires de documentation `///` ; les types viennent de la signature de la fonction. Seuls les éléments `pub fn` à la racine de la crate sont proposés. La crate facultative `provisa-sdk` enregistre les fonctions avec leurs balises comme constantes de compilation, et le compilateur tient chaque fonction à la forme de sa balise.

Les fonctions Rust ne sont ni `async` ni génériques. Rust lit toutes les balises que lit Python sauf `@discover`, qui n'est lu que depuis une source de code Python.

#### Balises {: #tags_3 }

Écrivez chaque balise sur sa propre ligne du commentaire de documentation de la fonction, ou enregistrez la fonction avec une macro du SDK à la racine de la crate.

**`@table`**

La fonction renvoie les lignes d'une table : un `Vec<T>`, un `impl Iterator<Item = T>`, ou l'un ou l'autre dans un `Result`. Elle ne prend rien, sa structure d'entrées, son contexte de lecture, ou sa structure d'entrées puis son contexte de lecture.

=== "Commentaire de documentation"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Region {
        pub code: String,
        pub name: String,
    }

    /// Sales regions.
    ///
    /// @table
    pub fn regions() -> Vec<Region> {
        vec![Region { code: "emea".into(), name: "Europe, Middle East and Africa".into() }]
    }
    ```

=== "SDK"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Region {
        pub code: String,
        pub name: String,
    }

    /// Sales regions.
    pub fn regions() -> Vec<Region> {
        vec![Region { code: "emea".into(), name: "Europe, Middle East and Africa".into() }]
    }

    provisa_sdk::table!(regions);
    ```

**`@loader` / `@loader N`**

Marque une fonction `@table` comme chargeur par lots. Provisa l'appelle une fois par lot de clés de jointure et passe les clés dans les `keys` du contexte de lecture, le hachage de chaque clé vers la clé. Avec `@loader N`, chaque lot compte au plus `N` clés.

Un loader Rust renvoie une table de hachage de chaque clé vers les lignes de cette clé, un `HashMap<String, Vec<T>>` ou un `BTreeMap`. Une lecture de la table qui n'est pas celle d'une jointure ne donne aucune clé ; la fonction répond à ses propres entrées sous une clé quelconque, et Provisa prend les lignes de chaque clé.

=== "Commentaire de documentation"

    ```rust
    use std::collections::HashMap;

    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct ScoreInputs {
        pub customer_id: Option<String>,
    }

    #[derive(Serialize)]
    pub struct Score {
        pub customer_id: String,
        pub score: f64,
    }

    /// The read context, as much of it as this code reads.
    #[derive(Deserialize)]
    pub struct ReadContext {
        pub keys: Option<HashMap<String, HashMap<String, String>>>,
    }

    /// Churn score of each customer in the batch.
    ///
    /// @table
    /// @loader
    pub fn churn_score(inputs: ScoreInputs, context: ReadContext) -> HashMap<String, Vec<Score>> {
        let keys = match context.keys {
            Some(keys) => keys,
            None => HashMap::from([(String::new(), inputs.customer_id.map(|id| ("customer_id".to_string(), id)).into_iter().collect())]),
        };
        keys.into_iter()
            .filter_map(|(hash, key)| {
                let id = key.get("customer_id")?.clone();
                Some((hash, vec![Score { customer_id: id, score: 0.82 }]))
            })
            .collect()
    }
    ```

=== "SDK"

    ```rust
    use std::collections::HashMap;

    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct ScoreInputs {
        pub customer_id: Option<String>,
    }

    #[derive(Serialize)]
    pub struct Score {
        pub customer_id: String,
        pub score: f64,
    }

    /// The read context, as much of it as this code reads.
    #[derive(Deserialize)]
    pub struct ReadContext {
        pub keys: Option<HashMap<String, HashMap<String, String>>>,
    }

    /// Churn score of each customer in the batch.
    pub fn churn_score(inputs: ScoreInputs, context: ReadContext) -> HashMap<String, Vec<Score>> {
        let keys = match context.keys {
            Some(keys) => keys,
            None => HashMap::from([(String::new(), inputs.customer_id.map(|id| ("customer_id".to_string(), id)).into_iter().collect())]),
        };
        keys.into_iter()
            .filter_map(|(hash, key)| {
                let id = key.get("customer_id")?.clone();
                Some((hash, vec![Score { customer_id: id, score: 0.82 }]))
            })
            .collect()
    }

    provisa_sdk::table!(churn_score, loader = true); // or loader = 50 for a batch of fifty
    ```

**`@stream`**

La fonction renvoie un itérateur, et chaque ligne est livrée au moment où elle est produite, sur les surfaces qui servent des abonnements. Un élément `Result<T, E>` termine le flux avec son erreur. Elle prend ce que prend une fonction `@table`.

=== "Commentaire de documentation"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct AuditInputs {
        pub since: i64,
    }

    #[derive(Serialize)]
    pub struct AuditEvent {
        pub seq: i64,
        pub action: String,
    }

    /// Audit events, each as it happens.
    ///
    /// @stream
    pub fn audit_events(inputs: AuditInputs) -> impl Iterator<Item = Result<AuditEvent, String>> {
        (inputs.since..).map(|seq| Ok(AuditEvent { seq, action: "login".into() }))
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct AuditInputs {
        pub since: i64,
    }

    #[derive(Serialize)]
    pub struct AuditEvent {
        pub seq: i64,
        pub action: String,
    }

    /// Audit events, each as it happens.
    pub fn audit_events(inputs: AuditInputs) -> impl Iterator<Item = Result<AuditEvent, String>> {
        (inputs.since..).map(|seq| Ok(AuditEvent { seq, action: "login".into() }))
    }

    provisa_sdk::stream!(audit_events);
    ```

**`@command`**

Une commande prend ses paramètres par valeur, chacun décodé avec serde. Un `Result` final est la façon dont elle échoue.

=== "Commentaire de documentation"

    ```rust
    /// Cancel one order.
    ///
    /// @command
    pub fn cancel_order(order_id: i64) -> Result<bool, String> {
        if order_id < 0 {
            return Err(format!("there is no order {order_id}"));
        }
        Ok(true)
    }
    ```

=== "SDK"

    ```rust
    /// Cancel one order.
    pub fn cancel_order(order_id: i64) -> Result<bool, String> {
        if order_id < 0 {
            return Err(format!("there is no order {order_id}"));
        }
        Ok(true)
    }

    provisa_sdk::command!(cancel_order);
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

Lie une `@command` à une table du code comme insertion, mise à jour ou suppression de cette table.

=== "Commentaire de documentation"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize, Deserialize)]
    pub struct Order {
        pub id: i64,
        pub total: f64,
    }

    /// Every order.
    ///
    /// @table
    pub fn orders() -> Vec<Order> {
        Vec::new()
    }

    /// Insert orders.
    ///
    /// @command
    /// @insert orders
    pub fn add_orders(rows: Vec<Order>) -> Result<i64, String> {
        Ok(rows.len() as i64)
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize, Deserialize)]
    pub struct Order {
        pub id: i64,
        pub total: f64,
    }

    /// Every order.
    pub fn orders() -> Vec<Order> {
        Vec::new()
    }

    /// Insert orders.
    pub fn add_orders(rows: Vec<Order>) -> Result<i64, String> {
        Ok(rows.len() as i64)
    }

    provisa_sdk::table!(orders);
    provisa_sdk::command!(add_orders, insert = "orders");
    ```

**`@query`**

Une commande dont le genre est une requête. Un paramètre typé `TableRef<Row>` prend une table gouvernée, dont les colonnes sont les champs de `Row`. Déclarez `TableRef` dans votre crate ; Provisa le connaît par son nom.

=== "Commentaire de documentation"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
        pub region: String,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Match {
        pub store_id: i64,
        pub region: String,
    }

    /// Match stores to regions.
    ///
    /// @query
    pub fn stores_in_regions(stores: TableRef<Store>, regions: TableRef<Region>) -> Result<Vec<Match>, String> {
        let _ = (stores.name, regions.name);
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
        pub region: String,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Match {
        pub store_id: i64,
        pub region: String,
    }

    /// Match stores to regions.
    pub fn stores_in_regions(stores: TableRef<Store>, regions: TableRef<Region>) -> Result<Vec<Match>, String> {
        let _ = (stores.name, regions.name);
        Ok(Vec::new())
    }

    provisa_sdk::query!(stores_in_regions);
    ```

**`@columns`**

Une transformation de colonnes par lot : chaque paramètre est les valeurs d'une colonne d'entrée, un `Vec`, et le résultat contient une ligne par ligne d'entrée.

=== "Commentaire de documentation"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Address {
        pub street: String,
        pub city: String,
    }

    /// Parse raw addresses.
    ///
    /// @columns
    pub fn parse_address(raw: Vec<String>) -> Result<Vec<Address>, String> {
        raw.iter()
            .map(|line| match line.split_once(',') {
                Some((street, city)) => Ok(Address { street: street.trim().into(), city: city.trim().into() }),
                None => Err(format!("{line} has no city")),
            })
            .collect()
    }
    ```

=== "SDK"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Address {
        pub street: String,
        pub city: String,
    }

    /// Parse raw addresses.
    pub fn parse_address(raw: Vec<String>) -> Result<Vec<Address>, String> {
        raw.iter()
            .map(|line| match line.split_once(',') {
                Some((street, city)) => Ok(Address { street: street.trim().into(), city: city.trim().into() }),
                None => Err(format!("{line} has no city")),
            })
            .collect()
    }

    provisa_sdk::columns!(parse_address);
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

La fonction qui maintient fraîche la table déposée `T`, à partir du curseur de sa dernière exécution. Chaque argument va sur une ligne `@change` à part.

=== "Commentaire de documentation"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Changed {
        pub store_id: i64,
        pub region_id: String,
        pub removed: bool,
        pub seq: i64,
    }

    /// Matches changed since the cursor.
    ///
    /// @change table=store_regions
    /// @change key=store_id,region_id
    /// @change removed=removed
    /// @change cursor=seq
    pub fn store_region_changes(
        stores: TableRef<Store>,
        regions: TableRef<Region>,
        since: Option<i64>,
    ) -> Result<Vec<Changed>, String> {
        let _ = (stores.name, regions.name, since);
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Changed {
        pub store_id: i64,
        pub region_id: String,
        pub removed: bool,
        pub seq: i64,
    }

    /// Matches changed since the cursor.
    pub fn store_region_changes(
        stores: TableRef<Store>,
        regions: TableRef<Region>,
        since: Option<i64>,
    ) -> Result<Vec<Changed>, String> {
        let _ = (stores.name, regions.name, since);
        Ok(Vec::new())
    }

    provisa_sdk::change!(
        store_region_changes,
        table = "store_regions",
        key = ["store_id", "region_id"],
        removed = "removed",
        cursor = "seq",
    );
    ```

**`@on-start`**

Appelée une fois au démarrage du code, avec rien ou les valeurs de configuration comme une table de correspondance nom vers valeur.

=== "Commentaire de documentation"

    ```rust
    use std::collections::HashMap;

    /// Called once on start.
    ///
    /// @on-start
    pub fn setup(values: HashMap<String, String>) -> Result<(), String> {
        match values.get("REGION") {
            Some(_) => Ok(()),
            None => Err("no REGION is set up".into()),
        }
    }
    ```

=== "SDK"

    ```rust
    use std::collections::HashMap;

    /// Called once on start.
    pub fn setup(values: HashMap<String, String>) -> Result<(), String> {
        match values.get("REGION") {
            Some(_) => Ok(()),
            None => Err("no REGION is set up".into()),
        }
    }

    provisa_sdk::on_start!(setup);
    ```

**`@on-stop`**

Appelée une fois à l'arrêt du code. Elle ne prend rien.

=== "Commentaire de documentation"

    ```rust
    /// Called once on stop.
    ///
    /// @on-stop
    pub fn teardown() {}
    ```

=== "SDK"

    ```rust
    /// Called once on stop.
    pub fn teardown() {}

    provisa_sdk::on_stop!(teardown);
    ```

**`@health`**

Renvoie l'état du code sous forme de texte. `ok` ou `healthy` est sain ; tout autre texte dit ce qui ne va pas.

=== "Commentaire de documentation"

    ```rust
    /// Returns the code's status.
    ///
    /// @health
    pub fn status() -> &'static str {
        "ok"
    }
    ```

=== "SDK"

    ```rust
    /// Returns the code's status.
    pub fn status() -> &'static str {
        "ok"
    }

    provisa_sdk::health!(status);
    ```

**`@requires NAME` / `@requires NAME:secret`**

Déclare une valeur de configuration dont le code a besoin, ou un secret. Dans le SDK, `requires` et `secret` sont des options de toute inscription sauf `on_stop!` et `health!`.

=== "Commentaire de documentation"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct Inputs {
        pub region: String,
    }

    #[derive(Serialize)]
    pub struct Row {
        pub id: i64,
    }

    /// Fetch rows.
    ///
    /// @table
    /// @requires REGION
    /// @requires API_KEY:secret
    pub fn fetch(inputs: Inputs) -> Result<Vec<Row>, String> {
        let _ = inputs.region;
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct Inputs {
        pub region: String,
    }

    #[derive(Serialize)]
    pub struct Row {
        pub id: i64,
    }

    /// Fetch rows.
    pub fn fetch(inputs: Inputs) -> Result<Vec<Row>, String> {
        let _ = inputs.region;
        Ok(Vec::new())
    }

    provisa_sdk::table!(fetch, requires = "REGION", secret = "API_KEY");
    ```

#### Types de paramètres {: #parameter-types_2 }

| Paramètre | Type | Remarques |
|---|---|---|
| Entrées | Une structure qui dérive `Deserialize` | Pour `@table` et `@stream`. Chaque champ est un paramètre de table ; un champ `Option` est facultatif. |
| Contexte de lecture | Une structure que le code déclare et nomme `ReadContext` | Pour `@table` et `@stream`, après les entrées. Déclarez ceux que vous lisez parmi les champs `filters`, `order_by`, `limit`, `columns` et `keys`. |
| Argument de table | Une structure générique que le code déclare et nomme `TableRef<Row>` | Pour `@command` et `@query` seulement. Les champs du type de ligne déclarent les colonnes d'entrée. |
| Paramètre de commande | Tout type que serde décode, pris par valeur | Jamais emprunté. |

#### Nommage des champs {: #field-naming_1 }

Les champs sont nommés comme serde les nomme : `rename`, `rename_all`, `skip`, `flatten` et `default` sont tous lus. Une énumération de variantes unitaires devient une énumération de leurs noms de variante (ou de leurs valeurs `rename`).

#### Alias de types de colonne {: #column-type-aliases_2 }

Ils viennent de `provisa-sdk`.

| Alias | Type Rust | Type de colonne |
|---|---|---|
| `Text` | `String` | text |
| `BigInt` | `i64` | bigint |
| `Double` | `f64` | double |
| `Boolean` | `bool` | boolean |

Pour les colonnes timestamp, date, numeric et json : employez directement `chrono::DateTime`, `chrono::NaiveDate`, `rust_decimal::Decimal` et `serde_json::Value`.

#### Alias de types de résultat et de flux {: #result-and-stream-type-aliases }

| Alias | Se développe en | Usage |
|---|---|---|
| `Rows<T>` | `Vec<T>` | Type de retour de `@table` |
| `Stream<T>` | `Box<dyn Iterator<Item = T>>` | Type de retour de `@stream` |
| `Batch<T>` | `Vec<T>` | Type de paramètre de `@columns` |
| `Results<T>` | `Vec<T>` | Type de retour de `@columns` |

Le SDK n'a aucune dépendance serde, donc il ne déclare ni `TableRef` ni `ReadContext`. Déclarez chacun dans votre crate ; Provisa les connaît par leur nom.

---

### Référence Spark {: #spark-reference }

Une source Spark n'a pas de script. C'est une connexion à un cluster, et ce que le cluster détient est servi depuis son catalogue. La logique que le cluster ne détient pas est une source de code Python ordinaire : ses fonctions ouvrent la session d'une source Spark par le nom de la source et s'exécutent sur le cluster de cette source.

La source de code Python a besoin du client Spark Connect parmi ses propres dépendances : `pyspark-client`, à la version du Spark du cluster. PyPI ne le propose qu'en sdist, et une source de code n'installe que des wheels ; livrez donc son wheel avec le code, nommé par chemin et hachage dans le `requirements.txt` du code, ou servez le wheel depuis l'index de paquets de l'organisation. Le worker atteint le cluster par son proxy de sortie, donc l'hôte du cluster doit figurer sur la liste d'autorisation de sortie ([le sandbox](#the-sandbox)), comme pour toute adresse que le code appelle.

#### Ouvrir une session {: #opening-a-session }

`provisa_services.spark.session(name)` renvoie une `SparkSession` sur le cluster de la source Spark `name` : le cluster propre de la source, ou le cluster Spark par défaut de l'organisation quand la source n'en nomme aucun, avec son identifiant stocké. Provisa enregistre chaque session ouverte dans la piste d'audit de l'organisation.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps


    @dataclass
    class SalesRow:
        region: str
        amount: float


    def sales() -> list[SalesRow]:
        """Daily sales by region.

        @table
        """
        spark = ps.spark.session("lakehouse")
        df = spark.sql("SELECT region, SUM(amount) AS amount FROM delta.sales GROUP BY region")
        return [SalesRow(r.region, r.amount) for r in df.collect()]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_sdk import table


    @dataclass
    class SalesRow:
        region: str
        amount: float


    @table
    def sales() -> list[SalesRow]:
        """Daily sales by region."""
        spark = ps.spark.session("lakehouse")
        df = spark.sql("SELECT region, SUM(amount) AS amount FROM delta.sales GROUP BY region")
        return [SalesRow(r.region, r.amount) for r in df.collect()]
    ```

#### Tables gouvernées sur le cluster {: #governed-tables-on-the-cluster }

Une `@query` peut prendre des tables Provisa gouvernées comme paramètres `TableRef`. `provisa_services.spark.dataframe(session, table)` lit la table par Arrow Flight SQL sous le rôle appelant et remet ses lignes à la session comme `DataFrame`, de sorte que le cluster ne voit que les lignes et colonnes que ce rôle peut lire.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_services import TableRef


    @dataclass
    class Order:
        region: str
        amount: float


    @dataclass
    class Total:
        region: str
        amount: float


    def regional_totals(orders: TableRef[Order]) -> list[Total]:
        """Totals of governed orders by region.

        @query
        """
        spark = ps.spark.session("lakehouse")
        frame = ps.spark.dataframe(spark, orders).groupBy("region").sum("amount")
        return [Total(r[0], r[1]) for r in frame.collect()]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Order:
        region: str
        amount: float


    @dataclass
    class Total:
        region: str
        amount: float


    @query
    def regional_totals(orders: TableRef[Order]) -> list[Total]:
        """Totals of governed orders by region."""
        spark = ps.spark.session("lakehouse")
        frame = ps.spark.dataframe(spark, orders).groupBy("region").sum("amount")
        return [Total(r[0], r[1]) for r in frame.collect()]
    ```

#### Appels {: #calls }

| Appel | Ce qu'il vous donne |
|---|---|
| `provisa_services.spark.session(name)` | Une `SparkSession` sur le cluster de la source Spark `name`, avec son identifiant stocké. |
| `provisa_services.spark.dataframe(session, table)` | Un argument `TableRef` gouverné comme `DataFrame` sur cette session, lu par Arrow Flight SQL sous le rôle appelant. |

#### Types de colonne {: #column-types_1 }

Les mêmes correspondances de types Python s'appliquent que pour tout resolver Python. Voir le tableau des types de colonne de la [référence Python](#python-reference).
