# SQL

Provisa lit le SQL de PostgreSQL, sur les noms de votre modèle. Cette page couvre les outils pour l'écrire dans le navigateur et les deux clauses que Provisa ajoute à PostgreSQL. La même instruction donne la même réponse quel que soit le moteur qui l'exécute, et les mêmes droits s'appliquent quelle que soit la façon dont elle est écrite.

## Écrire du SQL dans le navigateur {: #writing-sql-in-the-browser }

La page SQL a un éditeur et un **Canvas**. Le Canvas trace la même instruction sous forme de tables et de jointures : un changement dans l'un se voit donc dans l'autre. Faites-y glisser des tables depuis la barre latérale pour commencer une requête.

### Trouver comment les tables se relient {: #find-how-tables-connect }

Vous n'avez pas besoin de connaître les jointures à l'avance. Cliquez avec Maj enfoncée sur deux tables ou plus du Canvas et choisissez **How do these connect?** Provisa liste les façons les plus courtes d'aller de l'une à l'autre par des relations approuvées, et décrit chacune en une phrase :

> Chaque ligne d'orders correspond à une ligne de customers.

Pointez une route pour en voir l'aperçu. **Add these tables** la place dans la requête, avec les tables par lesquelles elle passe. Une table qui ne se joint à rien d'autre est marquée **Not connected**, et vous pouvez poser la même question à son seul sujet.

Les jointures qu'ajoute le Canvas gardent les lignes sans correspondance. Activez **Keep only matches** pour les écarter, ou réglez le type d'une seule jointure en cliquant dessus.

### Demander à Polly là où vous travaillez {: #ask-polly-where-you-are-working }

Sélectionnez une partie d'une instruction et appuyez sur Ctrl+' (⌘' sur un Mac). Une petite zone s'ouvre sous la sélection, où Polly peut expliquer le SQL, le corriger, l'optimiser ou faire ce que vous saisissez. La même zone s'ouvre depuis un message d'erreur et depuis l'en-tête d'une colonne de résultat.

Votre instruction reste telle quelle jusqu'à ce que vous choisissiez **Replace selection** ou **Insert below**. Si vous avez modifié le texte entre-temps, rien n'est écrit et la zone dit pourquoi. **Continue in Polly** déplace l'échange vers le panneau de Polly.

Pendant la saisie, les éditeurs SQL proposent vos domaines, leurs tables et leurs colonnes, ainsi que les mots-clés, fonctions et types utilisables ici. Les instructions que Provisa n'exécute pas, comme `COPY`, `GRANT` et `VACUUM`, ne sont pas proposées. Une commande qui envoie du SQL natif à une source fait exception : son éditeur propose les mots propres à PostgreSQL.

## PIVOT et UNPIVOT {: #pivot-and-unpivot }

PostgreSQL n'a aucune de ces deux clauses. Provisa ajoute les deux, dans la forme qu'utilise le T-SQL de SQL Server, avec des guillemets doubles autour des noms là où T-SQL met des crochets. Elles fonctionnent dans l'explorateur SQL, sur pgwire et Flight SQL, et dans la définition d'une vue.

Chacune porte sur un élément de `FROM` : une table, une vue ou une sous-requête.

### PIVOT : des lignes en colonnes {: #pivot-rows-into-columns }

```sql
FROM source PIVOT (aggregate(value) FOR column IN ("email", "phone")) AS name
```

Prenez une table avec une ligne pour chaque valeur que possède un client :

| hub_key | key_space | value |
| --- | --- | --- |
| 1 | email | `a@example.com` |
| 1 | phone | 555-0100 |
| 2 | email | `b@example.com` |

Ceci donne une ligne pour chaque `hub_key`, avec une colonne pour chaque nom listé :

```sql
SELECT *
FROM (SELECT hub_key, key_space, value FROM entities.customer__values) AS v
PIVOT (MAX(value) FOR key_space IN ("email", "phone")) AS g
```

| hub_key | email | phone |
| --- | --- | --- |
| 1 | `a@example.com` | 555-0100 |
| 2 | `b@example.com` | null |

- **Selon quoi elle regroupe.** Chaque colonne de la source que la clause ne nomme pas. Ne sélectionnez que celles que vous voulez dans une sous-requête, comme ci-dessus.
- **Les noms listés.** Chacun est la valeur recherchée et le nom de la colonne créée. Il est converti dans le type de la colonne à laquelle il est comparé : `FOR year IN ("2024", "2025")` fonctionne donc sur un entier. Pour donner un autre nom à une colonne, faites-le dans la liste du `SELECT`.
- **Les valeurs doivent être listées.** `FOR key_space IN (ANY)` et une sous-requête sont refusés, car les colonnes d'une réponse sont connues avant son exécution.
- **Un seul agrégat**, et le nom après `AS` est obligatoire.

### UNPIVOT : des colonnes en lignes {: #unpivot-columns-into-rows }

```sql
FROM source UNPIVOT (value FOR column IN ("email", "phone")) AS name
```

Ceci donne une ligne pour chaque colonne listée de chaque ligne. `value` et `column` sont les noms des deux colonnes créées :

```sql
SELECT id, kind, value
FROM crm.people
UNPIVOT (value FOR kind IN ("email", "phone")) AS u
```

Une colonne qui vaut null ne donne pas de ligne. Les colonnes listées doivent avoir un type commun. Si ce n'est pas le cas, convertissez-les vers un même type dans une sous-requête.

### Ce que chacune représente {: #what-each-stands-for }

Les deux sont des façons plus courtes d'écrire du SQL que vous pourriez écrire à la main. Provisa les remplace par ce SQL avant que quoi que ce soit d'autre ne lise l'instruction, et aucun moteur ne reçoit l'une ou l'autre clause. Le premier exemple signifie :

```sql
SELECT hub_key,
       MAX(CASE WHEN key_space = 'email' THEN value END) AS email,
       MAX(CASE WHEN key_space = 'phone' THEN value END) AS phone
FROM entities.customer__values
GROUP BY hub_key
```

Les droits s'appliquent donc comme à cette instruction. Les règles de lignes et les masques s'appliquent d'abord à la source, et quand `value` est masqué pour votre rôle, `email` et `phone` contiennent des valeurs masquées. Un PIVOT ne regroupe que selon les colonnes que votre rôle peut voir, et en nommer une qu'il ne peut pas voir est refusé.

Une vue enregistrée avec l'une de ces clauses est stockée comme le SQL qu'elle représente, et sa définition se lit ainsi quand vous l'ouvrez à nouveau. Un PIVOT directement sur une table regroupe selon les colonnes que la table possède à l'enregistrement de la vue. Pour regrouper selon une colonne ajoutée plus tard, enregistrez la vue à nouveau.

Une clause que Provisa ne peut pas remplacer est refusée avec la raison, et n'est jamais laissée hors de l'instruction. Trois raisons courantes :

| Le message dit | Faites ceci |
| --- | --- |
| The columns of the source are not known here | Nommez-les dans une sous-requête : `FROM (SELECT a, b FROM ...) AS source PIVOT (...)` |
| Its result would have two columns of one name | Laissez l'autre colonne hors de la sous-requête, ou donnez-lui un autre nom à cet endroit |
| It stands on a join | Placez la jointure dans une sous-requête qui nomme ses colonnes |

## Les étoiles que PostgreSQL n'a pas {: #stars-postgresql-doesnt-have }

Certains moteurs acceptent une étoile qui représente des colonnes choisies par un motif, ou une étoile là où PostgreSQL n'en a pas. Provisa les refuse sur tous les moteurs, dans une requête et à l'enregistrement d'une vue :

- `COLUMNS(...)`
- une étoile avec un motif, comme dans `* LIKE 'a%'`, ou avec `ILIKE`, `SIMILAR TO` ou `GLOB`
- `ORDER BY *`, `(*)`, `ROW(*)` et `* AS name`

Le message nomme la forme et vous demande de nommer les colonnes. Les étoiles propres à PostgreSQL fonctionnent comme d'habitude, dont `t.*`, `count(*)` et `ROW(t.*)`.
