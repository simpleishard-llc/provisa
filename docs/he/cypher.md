# תמיכה בשאילתות Cypher {: #cypher-query-support }

Provisa מתרגמת תת-קבוצה של openCypher ל-SQL דרך המודול `provisa/cypher/`. שאילתות מפוענחות על ידי parser‏ recursive-descent מותאם אישית (ללא ספריית Cypher חיצונית), נפתרות-סכמה (schema-resolved) מול המודל, ונפלטות כ-SQL, ואז מנותבות למנוע הביצוע היעד.

## תכונות ממומשות {: #implemented-features }

### Clauses

| Clause | סטטוס | הערות |
| -------- | -------- | ------- |
| `MATCH (n:Label)` | ✓ | דפוסי node עם תוויות, משתנים, מאפיינים inline |
| `OPTIONAL MATCH` | ✓ | פולט LEFT JOIN |
| `WHERE` | ✓ | תמיכה מלאה בביטויים; מוחל אחרי MATCH |
| `RETURN` | ✓ | Star, גישת מאפיין, ביטויים, aliases |
| `RETURN DISTINCT` | ✓ | פולט SELECT DISTINCT |
| `WITH` | ✓ | פולט CTE בעל-שם (`_w0`, `_w1`, …); תומך ב-`WITH … WHERE` |
| `ORDER BY` | ✓ | ASC / DESC |
| `SKIP` / `LIMIT` | ✓ | ממופה ל-SQL OFFSET / LIMIT |
| `UNION` / `UNION ALL` | ✓ | union רקורסיבי על פני תתי-AST |
| `CALL { … }` | ✓ | פירוק תת-שאילתת call ברמה-עליונה דרך `cypher_calls_to_sql_list` |
| `CALL { WITH x … }` | ✓ | תת-שאילתה מתואמת (correlated) → `CROSS JOIN LATERAL`; ראו §CALL מתואם |
| `CALL db.labels()` | ✓ | מחזיר תוויות node מהמודל; ללא תרגום SQL |
| `CALL db.relationshipTypes()` | ✓ | מחזיר סוגי קשר מהמודל |
| `CALL db.propertyKeys()` | ✓ | מחזיר את כל שמות מפתחות המאפיינים על פני כל סוגי ה-node |
| `UNWIND` | ✓ | הרחבת array-לשורות; הפריט הראשון הופך ל-FROM, הבאים הופכים ל-CROSS JOIN UNNEST |

### דפוסי Match {: #match-patterns }

| דפוס | סטטוס | הערות |
| --------- | -------- | ------- |
| `(n)` (node ללא תווית) | ✓ | UNION ALL על פני כל הטיפוסים הידועים |
| `(n:Label)` | ✓ | ממופה לטבלה הרשומה עבור אותו טיפוס GraphQL |
| `(n:Label {prop: val})` | ✓ | פילטר מאפיין inline הופך ל-WHERE |
| `(a)-[:TYPE]->(b)` | ✓ | מכוון, hop יחיד |
| `(a)<-[:TYPE]-(b)` | ✓ | מעבר אחורה; עמודות join הפוכות |
| `(a)-[]->(b)` | ✓ | כל קשר מכוון a→b; UNION ALL אם מספר טיפוסים תואמים |
| `(a)-[]-(b)` | ✓ | דו-כיווני; מתרחב ל-UNION ALL של כל הקשרים הקדימה והאחורה |
| `(a)-[:TYPE*..N]->(b)` | ✓ | אורך-משתנה עם גבול עליון; CTE רקורסיבי עבור self-referential, JOIN שטוח אחרת |
| `(a)-[:TYPE*]->(b)`, `[*n..]` | ✓ | אורך-משתנה בלי גבול עליון; עובר עד העומק המרבי (ראו להלן) |
| `(a)-[]->(b)-[]->(c)` | ✓ | JOIN-ים מרובי-hop משורשרים |
| `(n:DomainLabel)` | ✓ | תווית דומיין → תת-שאילתת UNION ALL על פני כל הטיפוסים בדומיין |
| `(n:A\|B)` | ✓ | חלופת תווית → דומיין אד-הוק מוזרק למפת התוויות; UNION ALL על פני טיפוסים תואמים |
| `shortestPath(…)` | ✓ | JOIN שטוח עבור endpoints הטרוגניים; CTE‏ WITH RECURSIVE עבור אותו-טיפוס/self-referential |
| `allShortestPaths(…)` | ✓ | כמו shortestPath ללא LIMIT 1 |

### ביטויים ופרדיקטים {: #expressions-and-predicates }

| תכונה | סטטוס | מיפוי SQL |
| --------- | -------- | ------------ |
| גישת מאפיין `n.prop` | ✓ | `n."prop"` |
| פרמטרים `$name` | ✓ | פוזיציוני `$N` |
| פרמטרים ישנים `{name}` | ✓ | מנורמל ל-`$name` בזמן פענוח |
| השוואה `=`, `<>`, `<`, `>`, `<=`, `>=` | ✓ | ישיר |
| `AND`, `OR`, `NOT` | ✓ | ישיר |
| `IS NULL` / `IS NOT NULL` | ✓ | ישיר |
| `IN [list]` | ✓ | SQL IN; תחביר סוגריים `[...]` של Cypher נכתב מחדש ל-`(...)` |
| `STARTS WITH` | ✓ | `starts_with(col, val)` |
| `ENDS WITH` | ✓ | `col LIKE CONCAT('%', val)` |
| `CONTAINS` | ✓ | `strpos(col, val) > 0` |
| `=~` regex | ✓ | `regexp_like(col, pattern)` |
| `exists(n.prop)` | ✓ | `(n.prop) IS NOT NULL` |
| `EXISTS { MATCH … }` | ✓ | תת-שאילתת `EXISTS (SELECT 1 FROM …)` מתואמת |
| `COUNT { MATCH … }` | ✓ | תת-שאילתת `(SELECT count(*) FROM …)` מתואמת |
| `COLLECT { MATCH … RETURN x }` | ✓ | תת-שאילתת `ARRAY(SELECT x FROM …)` מתואמת |
| `id(n)` | ✓ | המזהה השלם הקבוע של הצומת: זה ש-Bolt שולח עבורו ושפרוצדורת GDS מחזירה כ-`nodeId`. אין שני צמתים עם אותו מזהה, יהיו התוויות שלהם אשר יהיו. המפתח הוא מאפיין (`n._id`). `elementId(n)` הוא אותו מזהה כטקסט |
| `labels(n)` | ✓ | `ARRAY['Label']` |
| `keys(n)` | ✓ | `ARRAY['prop1', 'prop2', …]` |
| `type(r)` | ✓ | נפתר בזמן קומפילציה למחרוזת-ליטרל `'REL_TYPE'`; ללא עמודת runtime |
| `length(p)` | ✓ | `_t.hops` עבור נתיבי CTE רקורסיביים; `1` עבור נתיבי JOIN שטוחים |
| `CASE WHEN … THEN … ELSE … END` | ✓ | ישיר (צורות searched ו-simple) |
| GROUP BY משתמע | ✓ | פריטי RETURN לא-מצוברים הופכים למפתחות GROUP BY כאשר לפריט כלשהו יש אגרגט |

### הקרנות מפה (Map Projections) {: #map-projections }

| תחביר | מיפוי SQL |
| -------- | ------------ |
| `n { .prop1, .prop2 }` | `MAP(ARRAY['prop1','prop2'], ARRAY[n."prop1",n."prop2"])` |
| `n { .* }` | `MAP(ARRAY[all props...], ARRAY[n."col",...])`, מורחב מהסכמה |
| `n { .*, extra: expr }` | כל מאפייני הסכמה בתוספת מפתח בעל-שם; MAP משולב |
| `n { key: expr }` | `MAP(ARRAY['key'], ARRAY[expr])` |

**מאפייני אובייקט.** עמודה שמחזיקה אובייקט מוצהר (האובייקט המוטמע של טיפוס GraphQL מרוחק, או כל עמודה שנרשמה עם שדות אובייקט) היא מאפיין מסוג map: `RETURN n.address` מחזיר אותה כ-map, בכל צורה שהמנוע מחזיר אותה, והצומת `n` נושא אותה בין המאפיינים שלו. שדה GraphQL מרוחק שמצביע על טיפוס רשום, אובייקט אחד או רשימה, אינו מאפיין; מגיעים אליו דרך הקשר שלו.

### פונקציות אגרגציה {: #aggregation-functions }

| Cypher | SQL |
| -------- | ----- |
| `count(*)`, `count(x)` | ישיר |
| `count(DISTINCT x)` | `count(DISTINCT x)` |
| `collect(x)` | `array_agg(x)` |
| `avg`, `sum`, `min`, `max` | ישיר |
| `stDev(x)` | `stddev_samp(x)` |
| `stDevP(x)` | `stddev_pop(x)` |
| `percentileCont(x, p)` | `approx_percentile(x, p)` |
| `percentileDisc(x, p)` | `approx_percentile(x, p)` |

### פונקציות מחרוזת {: #string-functions }

| Cypher | SQL |
| -------- | ----- |
| `toLower(x)` | `lower(x)` |
| `toUpper(x)` | `upper(x)` |
| `ltrim(x)`, `rtrim(x)`, `trim(x)` | ישיר |
| `replace(x, a, b)` | ישיר |
| `reverse(x)` | ישיר |
| `split(x, d)` | ישיר |
| `left(x, n)` | `left(x, n)` |
| `right(x, n)` | `right(x, n)` |
| `substring(x, start, len)` | `substr(x, start+1, len)` (אינדקס 0→1) |
| `size(string)` | `char_length(string)` |
| `size(list)` | `cardinality(list)` |

### פונקציות המרת טיפוס {: #type-conversion-functions }

| Cypher | SQL |
| -------- | ----- |
| `toString(x)` | `CAST(x AS VARCHAR)` |
| `toInteger(x)` | `TRY_CAST(x AS BIGINT)` |
| `toFloat(x)` | `TRY_CAST(x AS DOUBLE)` |
| `toBoolean(x)` | `TRY_CAST(x AS BOOLEAN)` |
| `toStringOrNull`, `toIntegerOrNull`, `toFloatOrNull`, `toBooleanOrNull` | וריאנטים של `TRY_CAST` |

### פונקציות מתמטיות {: #math-functions }

| Cypher | SQL |
| -------- | ----- |
| `log(x)` | `ln(x)` (לוג טבעי) |
| `log2(x)` | `log2(x)` |
| `range(start, end)` | `sequence(start, end)` |
| `abs`, `sqrt`, `ceil`, `floor`, `round`, `sign` | מועברים כמו-שהם |

### פונקציות רשימה {: #list-functions }

| Cypher | SQL |
| -------- | ----- |
| `head(list)` | `element_at(list, 1)` |
| `last(list)` | `element_at(list, -1)` |
| `tail(list)` | `slice(list, 2, cardinality(list))` |
| `isEmpty(list)` | `cardinality(list) = 0` |

### List Comprehensions

| תחביר | מיפוי SQL |
| -------- | ------------ |
| `[x IN list \| f(x)]` | `transform(list, x -> f(x))` |
| `[x IN list WHERE p(x)]` | `filter(list, x -> p(x))` |
| `[x IN list WHERE p(x) \| f(x)]` | `transform(filter(list, x -> p(x)), x -> f(x))` |
| `any(x IN list WHERE p(x))` | `any_match(list, x -> p(x))` |
| `all(x IN list WHERE p(x))` | `all_match(list, x -> p(x))` |
| `none(x IN list WHERE p(x))` | `none_match(list, x -> p(x))` |
| `single(x IN list WHERE p(x))` | `cardinality(filter(list, x -> p(x))) = 1` |
| `reduce(acc = init, x IN list \| expr)` | `reduce(list, init, (acc, x) -> expr, acc -> acc)` |

### Pattern Comprehensions

| תחביר | מיפוי SQL |
| -------- | ------------ |
| `[(a)-[:R]->(b) \| b.prop]` | `ARRAY(SELECT b."prop" FROM ... WHERE a.fk = b.pk)` |
| `[(a)-[]->(b:Label) \| b.prop]` | טיפוס-מוסק מהמודל; אותה צורת תת-שאילתת ARRAY |

### תתי-שאילתות CALL מתואמות (Correlated) {: #correlated-call-subqueries }

`CALL { WITH x MATCH (x)-[:R]->(n) RETURN n.prop AS alias }` מתורגם ל-`CROSS JOIN LATERAL (SELECT n."prop" AS alias FROM ... WHERE x."pk" = n."fk")`. כללים:

- המשתנה מהיקף-חיצוני (`x`) חייב להופיע ב-`WITH`
- משתנים מיובאים מרובים (`WITH a, b`) נתמכים
- הקשר הראשון ב-MATCH הפנימי שמקורו הוא משתנה lateral-bound קובע את ה-`FROM` הפנימי ותנאי ה-join
- בלוקי `CALL { ... }` ברמה-עליונה שאינם-מתואמים (ללא `WITH`) מטופלים על ידי `cypher_calls_to_sql_list`

---

## כתיבות (Writes) {: #writes }

Cypher תומכת בשלושה דפוסי כתיבה דרך נקודת הקצה `/data/cypher`, המבוצעים על ידי `provisa/cypher/write_translator.py`.

| Cypher | SQL |
|---|---|
| `CREATE (n:Label {props})` | `INSERT INTO catalog.schema.table (cols) VALUES (vals)` |
| `MATCH (n:Label) WHERE … DELETE n` | `DELETE FROM catalog.schema.table WHERE …` |
| `MATCH (n:Label) WHERE … SET n.prop = val, …` | `UPDATE catalog.schema.table SET col = val, … WHERE …` |

שמות מאפיינים ממופים לעמודות דרך הסרת קידומת-דומיין ופתרון alias; ערכים סקלריים של Cypher נכפים (coerced) לטיפוס העמודה היעד. גוף התגובה נושא ספירת `affected_rows`.

המאפיין של צומת הוא השם המפורסם של העמודה שלו: הכינוי של העמודה כשיש לה כזה, אחרת השם לפי מוסכמת השמות, השם שבו GraphQL ו-SQL קוראים אותה, ב-`MATCH`, `RETURN`, `CREATE`, `SET` ו-`MERGE` באותו אופן.

שם שאינו מאפיין של התווית הוא null בכל מקום שבו הוא נקרא (`WHERE`, `RETURN`, `ORDER BY`, כל ביטוי), כפי שמאפיין חסר הוא ב-Neo4j. עמודה שהתווית אינה מפרסמת (עמודת אובייקט מנוהלת) או שהתפקיד אינו רשאי לראות נקראת באותו אופן, כ-null בלי סימן לכך שהיא קיימת. כתיבה אינה שקטה לעולם. `CREATE` או `SET` של שם כזה נדחה עם `<Label> has no property <name>`.

לכל צומת יש מאפיין מובנה אחד, `_id`, שהוא המפתח שלו. זה ערך עמודת המפתח, או במפתח מורכב זהות הצומת, `Label|v1|v2` (כל עמודת מפתח לפי סדר המפתח, ו-`|` או `\` בערך מוברחים ב-`\`). `_id` פועל ב-`WHERE`, ב-`RETURN` וב-`ORDER BY`, וכל צומת מודל שמוחזר נושא אותו בין המאפיינים שלו. לצומת שסשן גרף יצר אין מפתח שהצהרה כתבה. הוא נענה עם המאפיינים שניתנו לו (`CREATE (:X {prop: 42})` מחזיר `(:X {prop: 42})`), וה-`_id` שלו הוא הידית של הסשן עצמו עליו. במקום שבו עמודת `_id` של המקור היא המפתח, כמו באוסף MongoDB, המובנה קורא את אותו ערך.

כללים:

- התווית חייבת להיפתר בדיוק לטבלה רשומה אחת. תוויות דו-משמעיות או לא-ידועות הן שגיאות קשות; ללא התאמה מטושטשת (fuzzy). תוויות או טיפוסים חדשים לא ניתנים ליצירה דרך Cypher.
- כל כתיבה נשערת (gated) על הגבלות הכתיבה של הטבלה היעד: התפקיד זקוק לזכות `write` ולהרשאה לפעולה, והעמודות הנכתבות חייבות להופיע בהרשאה. תפקיד שאין לו אותן נדחה בזמן קומפילציה.
- מחבר המקור התומך חייב לתמוך ב-DML. מקורות read-only (פדרטיביים-Trino, Iceberg ללא מחבר Delta) דוחים כתיבות בזמן תרגום.
- קשר המגובה במפתח זר או בעמודות על אחת מטבלאות הקצה שלו הוא לקריאה בלבד. כתיבה אליו נדחית בשמו.
- קשר המגובה בטבלת junction רשומה ניתן לכתיבה כקשת. `CREATE (a)-[:TYPE]->(b)` מכניס את שורת ה-junction כששני הקצוות כבר הותאמו בהצהרה; `DELETE` של קשת כזו מוחק את השורה; `SET` של המאפיינים שלה מעדכן אותה. הכתיבה מנוהלת בדיוק כמו כל כתיבה אחרת על טבלת ה-junction: הגבלות כתיבה, כללי שורות, מסכות והקבלה של התפקיד חלים כולם. טיפוס קשר שהמודל אינו רושם, או כזה שרשום בין תוויות אחרות משני הצמתים שהוא מחבר, נדחה בשמו. שני צמתי הקצה חייבים להיות מותאמים באותה הצהרה; כתיבת קשר לעולם אינה יוצרת את צמתי הקצה שלה.
- כתיבות רצות דרך צינור הכתיבה המלא: הזרקת RLS ו-hooks לאחר-מוטציה (ביטול תוקף מטמון-תגובה, סימון-מיושן של materialized-view, אירועי שינוי Kafka, טעינה מחדש של טבלה חמה).
- `MERGE` נכתב מחדש ל-MATCH ואחריו CREATE תחת אותם כללי כתיבה שלמעלה. זו כתיבת מודל מנוהלת כשתווית התוצאה נוקבת בטבלת מודל אחת בדיוק, ואפמרלית אחרת.
- `DETACH DELETE` של צומת מודל מנוהל כשהתווית שלו נוקבת בטבלת מודל אחת בדיוק וכל קשר שהוא מנתק הוא שורת junction רשומה. קשר מפתח זר אינו ניתן לניתוק ונדחה בשמו.
- `REMOVE n:Label` מסיר תווית סשן מצומת. `REMOVE` של מאפייני צומת מודל נדחה.

---

## גישת פרוטוקול {: #protocol-access }

Cypher מגיעה לאותו צינור מנוהל על פני שתי תעבורות:

- **HTTP.** `POST /data/cypher` עם גוף JSON (`{"query": "...", "params": {...}}`). מחזיר שורות מוקלדות, או `affected_rows` עבור כתיבות. משתני גרף בסעיף `RETURN` מסודרים כ-JSON: nodes נושאים `id`, `label`, `tableLabel`, ו-`properties`; edges נושאים `identity`, `start`, `end`, `type`, `properties`, `startNode`, ו-`endNode`; paths נושאים `nodes`, `edges`, ו-`length`/`hops`. commands רשומים ניתנים לקריאה גם כאן דרך `CALL fn(args) YIELD col1, col2`, וארגומנטים פוזיציוניים ממופים לשמות הארגומנטים המוצהרים של ה-command לפי סדר.
- **Bolt.** שרת פרוטוקול בינארי תואם-Neo4j (קודק PackStream, framing מפוצל-chunk) המאפשר ל-Neo4j Browser, Bloom, ולדרייברי Bolt להריץ Cypher על פני הגרף הפדרטיבי. הוא מתחיל כאשר `PROVISA_BOLT_PORT` מוגדר לערך שאינו-אפס וכבוי כברירת מחדל; הגדירו `PROVISA_BOLT_CERT` / `PROVISA_BOLT_KEY` עבור TLS. אימות Bolt ממפה principal למשתמש ומסד-נתונים לתפקיד: `SHOW DATABASES` מציג רשומה אחת לכל זוג (תצוגה × תפקיד), בשם `provisa_<role>` (דומייני עסקים) או `provisa_ops_<role>` (עם דומייני system/meta/ops); `:use` בוחר את התפקיד והתצוגה הפעילים. קשרים מקבלים מזהי integer מתמידים דרך טבלת `rel_ids`, המשקפת את עיצוב `node_ids`. commands רשומים ניתנים לקריאה עם `CALL command(args)`, וארגומנטים פוזיציוניים ממופים לשמות הארגומנטים המוצהרים לפי סדר; פרוצדורות `CALL dbms.*` / `CALL db.*` מקבלות עדיפות.

### אנליטיקת גרף {: #graph-analytics }

אלגוריתמים על גרפים רצים דרך הפרוצדורות של ספריית Graph Data Science של Neo4j, שנקראות עם `CALL` ב-HTTP או ב-Bolt בשמות שלהן ב-Neo4j. הטילו גרף בעל שם, הריצו עליו אלגוריתם, ואז התאימו את התשובה לצמתים שלכם.

| פרוצדורה | מה היא עושה |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | מטילה גרף משתי שאילתות Cypher: אחת מחזירה את ה-`id` של כל צומת, והשנייה את ה-`source` וה-`target` של כל קשר |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | מטילה את כל הצמתים של התוויות שציינתם ואת הקשרים מהסוגים שציינתם ביניהם. כתבו תווית עם הדומיין שלה, כמו `'PetStore:Pets'` |
| [`gds.graph.list`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-list/) | מציגה את רשימת הגרפים שהטלתם |
| [`gds.graph.drop`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-drop/) | מסירה גרף מוטל |
| [`gds.pageRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/page-rank/) | נותנת ציון לכל צומת לפי הקשרים שמובילים אליו |
| [`gds.articleRank`](https://neo4j.com/docs/graph-data-science/current/algorithms/article-rank/) | PageRank שבו קשרים מצמתים שיש להם מעט קשרים נספרים פחות |
| [`gds.betweenness`](https://neo4j.com/docs/graph-data-science/current/algorithms/betweenness-centrality/) | נותנת ציון לכל צומת לפי מספר המסלולים הקצרים ביותר בין צמתים אחרים שעוברים דרכו |
| [`gds.closeness`](https://neo4j.com/docs/graph-data-science/current/algorithms/closeness-centrality/) | נותנת ציון לכל צומת לפי קרבתם של הצמתים שמגיעים אליו |
| [`gds.closeness.harmonic`](https://neo4j.com/docs/graph-data-science/current/algorithms/harmonic-centrality/) | קרבה לגרף שמורכב מחלקים נפרדים: הממוצע של 1 / מרחק |
| [`gds.degree`](https://neo4j.com/docs/graph-data-science/current/algorithms/degree-centrality/) | סופרת את הקשרים של כל צומת |
| [`gds.eigenvector`](https://neo4j.com/docs/graph-data-science/current/algorithms/eigenvector-centrality/) | נותנת ציון לכל צומת לפי הציונים של הצמתים שמובילים אליו |
| [`gds.wcc`](https://neo4j.com/docs/graph-data-science/current/algorithms/wcc/) | מוצאת את הרכיבים הקשירים בחולשה: קבוצות של צמתים שאין קשר בין קבוצה אחת לאחרת |
| [`gds.scc`](https://neo4j.com/docs/graph-data-science/current/algorithms/strongly-connected-components/) | מוצאת את הרכיבים הקשירים היטב: קבוצות שבהן כל צומת יכול להגיע לכל צומת אחר |
| [`gds.louvain`](https://neo4j.com/docs/graph-data-science/current/algorithms/louvain/) | מוצאת קהילות: קבוצות שבתוכן יש יותר קשרים משהיו באקראי |
| [`gds.leiden`](https://neo4j.com/docs/graph-data-science/current/algorithms/leiden/) | מוצאת קהילות כמו Louvain, בלי להשאיר קהילה שמחוברת בצורה גרועה |
| [`gds.labelPropagation`](https://neo4j.com/docs/graph-data-science/current/algorithms/label-propagation/) | מוצאת קהילות על ידי מתן התווית שיש לרוב השכנים לכל צומת |
| [`gds.triangleCount`](https://neo4j.com/docs/graph-data-science/current/algorithms/triangle-count/) | סופרת את המשולשים שכל צומת הוא חלק מהם |
| [`gds.localClusteringCoefficient`](https://neo4j.com/docs/graph-data-science/current/algorithms/local-clustering-coefficient/) | מחזירה את חלקם של שכני הצומת שהם שכנים זה של זה |
| [`gds.kcore`](https://neo4j.com/docs/graph-data-science/current/algorithms/k-core/) | נותנת לכל צומת את ערך הליבה שלו: ה-k הגדול ביותר שעבורו הוא שייך לקבוצה שבה לכל צומת יש k קשרים |
| [`gds.nodeSimilarity`](https://neo4j.com/docs/graph-data-science/current/algorithms/node-similarity/) | מוצאת את הצמתים הדומים ביותר לפי הצמתים שהקשרים שלהם מובילים אליהם |
| [`gds.knn`](https://neo4j.com/docs/graph-data-science/current/algorithms/knn/) | מוצאת את השכנים הקרובים ביותר של כל צומת לפי ערכי מאפייני הצומת שתציינו |
| [`gds.shortestPath.dijkstra`](https://neo4j.com/docs/graph-data-science/current/algorithms/dijkstra-source-target/) | מוצאת את המסלול הקצר ביותר מצומת אחד לצומת אחר או לכמה צמתים |
| [`gds.allShortestPaths`](https://neo4j.com/docs/graph-data-science/current/algorithms/all-pairs-shortest-path/) | נותנת את המרחק בין כל שני צמתים שמסלול מחבר ביניהם |
| [`gds.bfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/bfs/) | מבקרת בצמתים שצומת מקור מגיע אליהם, הקרובים תחילה |
| [`gds.dfs`](https://neo4j.com/docs/graph-data-science/current/algorithms/dfs/) | מבקרת בצמתים שצומת מקור מגיע אליהם, ועוקבת תחילה אחר כל ענף עד סופו |
| [`gds.spanningTree`](https://neo4j.com/docs/graph-data-science/current/algorithms/minimum-weight-spanning-tree/) | מוצאת עץ שמחבר את צומת המקור לכל צומת שהוא מגיע אליו |
| [`apoc.path.spanningTree`](https://neo4j.com/docs/apoc/current/overview/apoc.path/apoc.path.spanningTree/) | נותנת מסלול אחד לכל צומת שצומת ההתחלה מגיע אליו, לפי סוג קשר, תווית ועומק |
| [`apoc.algo.dijkstra`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.dijkstra/) | מוצאת את המסלול הזול ביותר בין שני צמתים, לפי מאפיין קשר שתציינו |
| [`apoc.algo.allSimplePaths`](https://neo4j.com/docs/apoc/current/overview/apoc.algo/apoc.algo.allSimplePaths/) | נותנת כל מסלול בין שני צמתים שאינו מבקר באף צומת פעמיים, עד לאורך שתציינו |
| [`gds.pageRank.write`](https://neo4j.com/docs/graph-data-science/current/algorithms/page-rank/) | מריצה את `gds.pageRank` ושומרת את הציון של כל צומת כמאפיין על הצומת, בסשן הגרף שלכם |
| [`gds.wcc.write`](https://neo4j.com/docs/graph-data-science/current/algorithms/wcc/) | מריצה את `gds.wcc` ושומרת את הרכיב של כל צומת כמאפיין על הצומת, בסשן הגרף שלכם |
| `gds.util.asNode` | מחזירה את הצומת ש-`nodeId` מייצג |
| `gds.util.asNodes` | מחזירה את הצמתים שרשימה של ערכי `nodeId` מייצגת, לפי סדר הרשימה |

לכל אלגוריתם שלושת המצבים האלה. `gds.pageRank.stream` מחזירה שורה לכל צומת, `gds.pageRank.stats` מחזירה סיכום של הריצה, ו-`gds.pageRank.mutate` שומרת את התוצאה כמאפיין בגרף המוטל. ל-`gds.pageRank` ול-`gds.wcc` יש מצב רביעי: `gds.pageRank.write` ו-`gds.wcc.write` שומרות את התוצאה כמאפיין על הצמתים עצמם, בתוך [סשן הגרף](#graph-session) שלכם. `gds.leiden`, `gds.triangleCount`, `gds.localClusteringCoefficient`, `gds.kcore` ו-`gds.spanningTree` פועלות רק על קשרים לא מכוונים, כמו ב-Neo4j: הטילו אותם עם `gds.graph.project` ו-`{orientation: 'UNDIRECTED'}`. פרוצדורת GDS שאינה בטבלה נדחית בשמה.

פרוצדורות הדמיון והמסלולים שונות מכך בארבעה דברים. ל-`gds.shortestPath.dijkstra` ול-`gds.dfs` אין מצב `stats`, ול-`gds.allShortestPaths` יש רק `stream`. ה-`mutate` שלהן מוסיף קשרים לגרף המוטל, מהסוג ש-`mutateRelationshipType` נוקב בו. `gds.knn` משווה מאפייני צומת ש-`mutate` קודם שמר, כי היטל אינו מכיל אחרים. כל קשר נחשב למרחק של 1. שלוש פרוצדורות ה-`apoc` אינן צריכות היטל: הן עוקבות אחר הקשרים שהתפקיד שלכם רשאי לראות.

ארגומנט של צומת, כמו `sourceNode`, `targetNodes` או צומת ההתחלה של פרוצדורת `apoc`, מקבל צומת שהמשפט שלכם מצא או מזהה צומת. עמודת `path` היא מסלול: מנהל התקן של Bolt קורא אותה ככזה, דף Graph מצייר אותה, ו-`nodes(path)`, `relationships(path)` ו-`length(path)` קוראות אותה.

הדוגמה הזו מדרגת את חיות המחמד של הדמו לפי בני הלוויה שלהן. שלחו כל פקודה בנפרד. תחילה הטילו את הגרף:

```cypher
CALL gds.graph.project.cypher(
  'companions',
  'MATCH (p:PetStore:Pets) RETURN id(p) AS id',
  'MATCH (a:PetStore:Pets)-[:BONDED_PAIR|LITTERMATE|SHARES_ENCLOSURE]->(b:PetStore:Pets) RETURN id(a) AS source, id(b) AS target'
)
YIELD graphName, nodeCount, relationshipCount
```

התשובה היא 7 צמתים ו-6 קשרים. קראו את הציונים:

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
```

`nodeId` הוא מספר שלם: אותו מזהה שלקוחות Neo4j מקבלים עבור הצומת. בשתי השאילתות `id(p)` מייצג אותו. הציונים מחושבים לפי הנוסחה של Neo4j, ולכן הם אינם מנורמלים לסכום 1. העבירו את `nodeId` אל `gds.util.asNode` כדי לקרוא את חיות המחמד עצמן:

```cypher
CALL gds.pageRank.stream('companions') YIELD nodeId, score
RETURN gds.util.asNode(nodeId).name AS name, score ORDER BY score DESC LIMIT 3
```

| name | score |
| --- | --- |
| Rabbit 1 | 0.478 |
| Lion 3 | 0.395 |
| Dog 1 | 0.386 |

כדי לשמור את הציונים על חיות המחמד, כתבו אותם. `writeProperty` קובע את שם המאפיין:

```cypher
CALL gds.pageRank.write('companions', {writeProperty: 'score'}) YIELD nodePropertiesWritten
```

כל פקודה מאוחרת יותר בסשן הגרף שלכם קוראת אותו, דרך HTTP ודרך Bolt:

```cypher
MATCH (p:PetStore:Pets) RETURN p.name AS name, p.score AS score ORDER BY score DESC LIMIT 3
```

דבר אינו נכתב למקור, והציונים נעלמים כשהסשן מסתיים. הסקריפט של הסשן כולל את הפקודות ששמרו אותם. `writeProperty` שהמודל כבר משתמש בו עבור הצמתים האלה, כמו `name`, נדחה.

הסירו את הגרף כשתסיימו:

```cypher
CALL gds.graph.drop('companions') YIELD graphName
```

הטלה נקראת תחת התפקיד שלכם, ולכן היא מכילה רק את הצמתים והקשרים שמותר לכם לראות. היא שייכת לכם בלבד ונשמרת כל עוד [סשן הגרף](#graph-session) שלכם קיים. היא מכילה את מבנה הגרף: משקלי קשרים, מאפייני התחלה וציונים המותאמים לצמתים מסוימים (`sourceNodes`) נדחים.

---

## סשן גרף {: #graph-session }

לכל principal יש סשן גרף אחד, שמשותף לחיבורי ה-Bolt שלו, לבקשות Cypher ב-HTTP ולקריאות MCP. בתוך הסשן הזה אפשר ליצור צמתים וקשרים שקיימים רק בסשן, גלויים ל-principal הזה בלבד, ולקרוא אותם לצד נתוני המודל המנוהלים באותה שאילתה.

### יצירת צמתים אפמרליים {: #creating-ephemeral-nodes }

`CREATE` שנוקב בתווית שהמודל אינו רושם מפיק צומת אפמרלי. התוויות עוקבות אחר אותה מוסכמת `Domain:Table` כמו צמתי המודל, עם דומיין שמור אחד, `Session`:

```cypher
CREATE (:Session:Note {text: 'follow up tomorrow'})
CREATE (:Note {text: 'draft'})           -- resolves to Session:Note
```

התווית החופשית הראשונה ב-`CREATE` הופכת לטבלת האחסון של הצומת בדומיין הסשן. כל תווית נוספת היא תג: היא נכנסת לטבלת `node_labels` של הסשן כך ש-`MATCH (n:Tag)` מוצא את הצומת ו-`labels(n)` מפרט את כל התוויות שלו. `CREATE` שנוקב בתווית דומיין נדחה בשמו; צמתי סשן לעולם אינם מצטרפים לדומיין מנוהל.

`CREATE` שנוקב בטבלת מודל אחת בדיוק וללא תוויות חופשיות הוא כתיבת מודל מנוהלת, כמו קודם.

### יצירת קשרים אפמרליים {: #creating-ephemeral-relationships }

קשר אפמרלי יכול לשאת כל שם טיפוס. כששם הטיפוס שלו תואם טיפוס junction רשום ושני צמתי הקצה הם צמתי מודל שהותאמו, זו כתיבת junction מנוהלת (ראו §כתיבות). כל קשר אחר, עם קצה אפמרלי אחד או עם טיפוס שהמודל אינו רושם, הוא בהיקף הסשן.

```cypher
MATCH (c:Customer {id: 42})
CREATE (n:Note {text: 'call back'})
CREATE (c)-[:HAS_NOTE]->(n)
```

שורת `Customer` מנוהלת; ה-`Note` וה-`HAS_NOTE` הם של הסשן בלבד.

### קריאת נתוני סשן לצד נתונים מנוהלים {: #reading-session-data-beside-governed-data }

`MATCH` על תווית עם התאמות סשן מתרחב וכולל את ההתאמות האלה לצד שורות המודל, תחת הממשל של התפקיד. תוויות בלי התאמות סשן מהודרות בדיוק כמו קודם, ושום דבר אינו משתנה לסשן שאינו מחזיק אובייקטים אפמרליים.

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

אם הסשן מחזיק צמתי `Note`, זה מחזיר לקוחות מהמודל מצורפים להערות הסשן שלהם. שורות `Customer` המנוהלות נקראות תחת כללי השורות והמסכות של התפקיד כמו תמיד.

`labels(n)` על צומת מודל מחזיר את `Domain:Table` שלו בתוספת כל תג סשן שהוספתם עם `SET n:Tag`. על צומת אפמרלי הוא מחזיר את התוויות ש-`CREATE` נתן לו.

### הוספה והסרה של תוויות על צמתים חיים {: #adding-and-removing-labels-on-live-nodes }

`SET n:Label` מוסיף תווית לכל צומת בסשן. על צומת מודל הוא רושם תג סשן; המודל עצמו אינו משתנה. `REMOVE n:Label` מסיר תג סשן מצומת מודל, או כל תווית מצומת אפמרלי. כתיבות תוויות על צמתי מודל מסתיימות עם הסשן.

### היקף הסשן {: #session-scope }

הסשן שייך ל-principal בכל משטח: Bolt, Cypher ב-HTTP ו-MCP. הוא נשמר לכל principal ונשמר למשך `temp_tables.graph_session_retention_days` אחרי השימוש האחרון בו. הוא מסתיים כש-principal מנקה אותו, כשהזכויות של ה-principal משתנות, או כשתקופת השמירה פוקעת.

טבלה זמנית של SQL שייכת לחיבור שלה עצמו ואינה חלק מסשן הגרף; רק סשן הגרף משותף בין החיבורים של principal.

### ניקוי הסשן {: #clearing-the-session }

נקו את הסשן מעמוד Cypher (`DELETE /data/cypher/session`) או דרך כלי ה-MCP. ל-Bolt אין פרוצדורה לכך.

---

## מגבלות {: #limitations }

### אילוצי עיצוב {: #design-constraints }

1. **פסוקיות כתיבה נתמכות:**
   - `CREATE`
   - `MATCH … SET`
   - `MATCH … DELETE`
   - `MERGE`
   - `DETACH DELETE`

   כל אחת מבוצעת ככתיבת טבלה מנוהלת. `MERGE` מריץ MATCH ואחריו CREATE תחת אותם כללי כתיבה. `DETACH DELETE` מנוהל כשלצומת יש יעד מודל מדויק וכל קשר מנותק הוא junction רשום. `REMOVE n:Label` מסיר תווית סשן; `REMOVE` של מאפייני צומת מודל נדחה. פרוצדורות APOC אינן נתמכות.

2. **מאפייני קשר קיימים רק בקשתות מגובות junction.** קשת שמוצהרת על זוג עמודות של מפתח זר קיימת רק כמטא-נתוני צירוף במודל ואינה שומרת תכונות, ולכן `WHERE r.since > 2020` או `RETURN r.weight` חסרי משמעות עליה. קשת שמוצהרת על טבלת צומת כן נושאת אותן. שאר העמודות של טבלת הקישור הן מאפייני הקשר, ו-`RETURN r` מחזיר אותן. `WHERE` על אחת מהן מהודר לפרדיקט על ה-alias של הצומת, ולכן הוא מגביל את המעבר עצמו במקום לסנן שורות אחרי ההרכבה. טבלת הצומת מוסרת מצד הצמתים של סכמת הגרף, כי כאן היא קשת, ובכל מקום אחר טבלה.

3. **מעבר דו-כיווני** `(a)-[]-(b)` נכתב מחדש כ-UNION ALL קדימה ואחורה של כל קשר מכוון תואם במודל. לכל קשר במודל יש כיוון, והתחביר הדו-כיווני הוא קיצור שמתרחב לשני הכיוונים. הענפים הנוספים נפלטים ברמה החיצונית ביותר של השאילתה. תבנית MATCH מאוחרת יותר באותה שאילתה אינה משוכפלת בין הענפים, וזה מגביל תבניות דו-כיווניות בשאילתה עם כמה פסוקיות MATCH.

4. **נתיב לא-חסום נעצר בעומק המרבי.** דפוס אורך-משתנה בלי גבול עליון (`[*]`, `[*2..]`, או `shortestPath` לא-חסום) עובר עד העומק המרבי, 1000 hops כברירת מחדל. מעבר אינו לוקח את אותו קשר פעמיים באותו נתיב, ולכן בגרף סופי הוא מסתיים מעצמו. המגבלה היא רשת ביטחון. מעבר שמגיע אליה ועדיין יכול להמשיך נכשל עם `variable-length path exceeded the maximum depth 1000`; לעולם לא תקבלו תשובה שנחתכה בשקט. כתבו גבול עליון (`[*..10]`) כשאתם יודעים כמה עמוק הנתונים הולכים.

   המרבי הוא הגדרת המפעיל `server.limits.graph_depth_limit` (משתנה הסביבה `PROVISA_GRAPH_DEPTH_LIMIT`). היא נכנסת לתוקף לשאילתה הבאה, ונתיבי מאפיין של SPARQL חולקים אותה.

   ```yaml
   server:
     limits:
       graph_depth_limit: 200
   ```

### הערות התנהגות {: #behaviour-notes }

5. **`shortestPath` על נתיבים שאינם-self-referential משתמש ב-JOIN שטוח בלי סידור hops.** כשטיפוסי ההתחלה והסיום שונים ובסכמה אין קשר self-referential, המתרגם פולט שרשרת JOIN שטוחה לאורך נתיב הסכמה הקצר ביותר. נתיב הקוד הזה לא עוקב אחרי hops, ולכן הוא לא פולט `ORDER BY hops`. התוצאה היא נתיב הסכמה הקצר ביותר מבחינה מבנית. הוא עשוי להיות שונה מהנתיב הקצר ביותר דרך הנתונים על פני כמה שורות.

6. **נתיבי סכמה מרובים מייצרים `UNION ALL`.** כאשר שני נתיבי סכמה בעלי אותה ספירת-hop מחברים את אותם טיפוסי התחלה וסיום (למשל `Person -[WORKS_AT]-> Company` ו-`Person -[MANAGES]-> Company`), שניהם נפלטים כענפי `UNION ALL`. הסרת כפילויות של שורות המופיעות בשני הענפים אינה מבוצעת.

7. **`RelationshipMapping` אחד לכל צירוף מקור→יעד וצירוף rel_type.** אם שני שדות GraphQL על אותו טיפוס מקור מייצרים את אותה מחרוזת `rel_type` (לאחר uppercasing) לאותו טיפוס יעד, הרישום השני דורס את הראשון ב-`CypherLabelMap.relationships`. מפתח הקשר כולל שמות טיפוס מקור ויעד, כך שצירופי מקור/יעד שונים עם אותו שם טיפוס מקבלים כל אחד רשומה משלו ואינם מושפעים.

8. **CTE-ים בסעיף `WITH` נקראים `_w0`, `_w1`, …** שמות מוקצים פוזיציונית בתוך קריאת תרגום יחידה. הרכבת מספר שאילתות מתורגמות (למשל ב-batch) יכולה לייצר שמות CTE מתנגשים אם הן משורשרות באופן נאיבי.

### כיסוי ביטויים ודפוסים {: #expression-and-pattern-coverage }

ביטויי Cypher מפוענחים ל-AST ומורדים node-ל-node ל-SQL (`provisa/cypher/expr_parser.py`, `provisa/gql/expr_visitor.py`). הדקדוק עוקב אחר מגדל העדיפויות `oC_Expression` של openCypher. נתמך: ליטרלים, פרמטרים, גישת מאפיין, `n.prop`, אינדקס ו-slice, אריתמטיקה (`+ - * / % ^`), השוואה, `IN`, `STARTS WITH` / `ENDS WITH` / `CONTAINS` / `=~`, `IS [NOT] NULL`, בוליאני `AND` / `OR` / `XOR` / `NOT`, `CASE`, ליטרלי רשימה ומפה, comprehensions של רשימה ודפוס (כולל קשירת נתיב `p = (…)`), הקרנת מפה, `reduce`, המכמתים (quantifiers) `all` / `any` / `none` / `single`, תתי-שאילתות אקזיסטנציאליות, וקריאות פונקציה.

9. **תוויות קבועות; אינכם יכולים ליצור טיפוסי אובייקט דרך Cypher.** תווית נפתרת לדומיין מוכר, לטיפוס אובייקט מוכר או ל-`domain:object_type` מוסמך, הקבוצה הסגורה שהסכמה הרשומה מגדירה. Cypher לעולם לא מוסיף תווית או טיפוס חדשים. אפשר ליצור מופעים רק של טיפוסים שכבר מוגדרים במקור נתונים שניתן לכתוב אליו: `CREATE` כותב שורות לטבלה כזו (ראו §Writes) ואינו יכול להגדיר תווית או טיפוס חדשים. שתי צורות התווית מתקבלות ומשמעותן אותה בדיקה, הצורה הסופית `n:Label` והצורה המפורטת `n IS :Label` (עם השלילה `n IS NOT :Label`). תווית מוסמכת נכתבת `n:domain:object_type`.

10. **`shortestPath` ו-`allShortestPaths` פועלים רק בתוך `MATCH`.** בתבנית (`MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person))`) הם מתורגמים ל-CTE מסוג `WITH RECURSIVE` ודורשים צומתי מקור ויעד עם תוויות. הם אינם נתמכים במיקום של ביטוי, לדוגמה `RETURN shortestPath((a)-[*]->(b))` או `WHERE length(shortestPath((a)-[*]->(b))) < 5`. הכתיבה הרקורסיבית מחדש מונעת מפסוקית ה-`MATCH`, ואין תת-שאילתה מתואמת שתישא אותה.

11. **List comprehensions, `REDUCE`, ומכמתים פועלים על ערכי רשימה; pattern comprehensions חוצות (traverse).** `reduce(...)`, `all/any/none/single(...)` וה-list comprehension `[x IN list | …]` פועלים על ביטוי רשימה ומתורגמים לפונקציות הרשימה מסדר גבוה של המנוע. הם עצמם לא עוברים על הגרף. ה-**pattern** comprehension `[(a)-[:R]->(b) WHERE p | e]` כן חוצה: תבנית הגרף שלה מטופלת כתת-שאילתה מתואמת, ולכן המקור שלה הוא מעבר. כדי להזין תוצאות מעבר לצורות הרשימה, השתמשו ב-`nodes(p)` / `relationships(p)` / `collect(...)`, או ב-pattern comprehension ישירות.
