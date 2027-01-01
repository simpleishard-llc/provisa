# Cypher על הנתונים הרלציוניים שלכם {: #cypher-over-your-relational-data }

**הטבלאות שלכם כבר הן גרף.** שורה היא צומת. מפתח זר או טבלת junction הם קשר. Provisa מאפשרת לכם לשאול אותן ב-Cypher במקום שבו הן נמצאות, בלי מה להעתיק ובלי מסד נתוני גרף לטעון.

```cypher
MATCH (c:Customer)-[:PLACED]->(o:Order)
WHERE o.total > 1000
RETURN c.name, count(o) AS orders
ORDER BY orders DESC
```

## איך טבלאות הופכות לגרף {: #how-tables-become-a-graph }

| במודל שלכם | ב-Cypher |
|---|---|
| טבלה | תווית |
| שורה | צומת |
| עמודה | מאפיין של צומת |
| מפתח זר מלא | קשר אחד, בלי מאפיינים |
| שורת junction | קשר אחד |
| שאר העמודות של ה-junction | מאפיינים על הקשר |
| עמודת הסוג של ה-junction, אם יש לה | הסוג של אותו קשר |

אתם רואים רק מה שהתפקיד שלכם רשאי לראות. כללי שורות ומיסוך חלים על שאילתת Cypher כמו על SQL, וקשר לטבלה שהתפקיד שלכם לא יכול לקרוא לא מתאים לשום דבר.

בקריאה, מפתח זר עובד בדיוק כמו טבלת junction. הוא מחזיק פחות: כל שורה מצביעה על שורה אחרת אחת לכל היותר, ולקישור אין מאפיינים.

## השתמשו במה שאתם מכירים {: #use-what-you-know }

Provisa עוברת 3,570 מתוך 3,880 המקרים בחבילת הבדיקות הסטנדרטית של openCypher ואינה נכשלת באף אחד. 310 האחרים מדולגים בכוונה, ו[דף ההתאמה](conformance/cypher.md) נותן את הסיבה לכל אחד.

Neo4j Browser והדרייברים של Neo4j מתחברים [על Bolt](#connect). הספריות האלה מצורפות:

- **אלגוריתמי גרף.** 22 מספריית Graph Data Science של Neo4j רצים בשמות שלהם ב-Neo4j, ביניהם PageRank ו-Louvain. ראו [ניתוח גרפים](#graph-analytics).
- **APOC.** יש לכם הקריאות שאנשים משתמשים בהן בדרך כלל כדי לבדוק סכמה, לעקוב אחרי נתיבים ולעבוד עם טקסט, רשימות ותאריכים. [ערכת ה-APOC ש-Provisa מספקת](commands.md#the-apoc-set-provisa-ships) נוקבת בכל אחת.

כמה דברים שונים מ-Neo4j. תווית שאין במודל נדחית, כדי ששגיאת הקלדה לא תיראה כמו תשובה ריקה. זמנים נשמרים בדיוק של מיקרו-שנייה.

---

## התחברות {: #connect }

Cypher מגיע לנתונים שלכם בשלוש דרכים, כולן תחת אותו ממשל.

**HTTP.** שלחו `POST /data/cypher` עם גוף JSON: `{"query": "...", "variables": {...}}`. קריאה מחזירה שורות מוקלדות, וכתיבה מחזירה `affected_rows` עם ספירות של מה שיצרה, קבעה ומחקה. צמתים, קשרים ונתיבים ב-`RETURN` חוזרים כ-JSON:

| ערך | שדות |
|---|---|
| צומת | `id`, `label`, `tableLabel`, `properties` |
| קשר | `identity`, `start`, `end`, `type`, `properties`, `startNode`, `endNode` |
| נתיב | `nodes`, `edges` |

**Bolt.** Neo4j Browser, Bloom ודרייברי Bolt מתחברים ל-Provisa כמו לשרת Neo4j. הגדירו ל-`PROVISA_BOLT_PORT` ערך שאינו אפס כדי להפעיל אותו; הוא כבוי כברירת מחדל. עבור TLS, הגדירו `PROVISA_BOLT_CERT` ו-`PROVISA_BOLT_KEY`.

התחברו עם `bolt://` או `neo4j://`, או עם `bolt+s://` או `neo4j+s://` על TLS. דרייבר `neo4j://` שואל באילו שרתים להשתמש, ו-Provisa עונה בכתובת שהדרייבר התחבר אליה, ולכן proxy או פורט ממופה של קונטיינר עובד. לקוח שלא שולח כתובת מקבל את `PROVISA_HOSTNAME` (`server.hostname`) ואת פורט ה-Bolt. אם זה לא מוגדר, הבקשה נכשלת ונוקבת בהגדרה.

אתם נכנסים ל-Bolt כמשתמש Provisa שלכם, ומסד הנתונים שאתם בוחרים הוא התפקיד שלכם. `SHOW DATABASES` מפרט את `provisa_<role>`, שמחזיק את התחומים העסקיים שלכם, ואת `provisa_ops_<role>`, שמוסיף את תחומי המערכת. עברו ביניהם עם `:use`.

**Arrow Flight.** Flight שולח את התוצאה כאצוות רשומות של Arrow. השתמשו בו כדי להעביר תוצאה גדולה ל-data frame או לקובץ. ראו [ייצוא תוצאות Cypher גדולות עם Arrow Flight](cypher-over-flight.md).

על HTTP ו-Bolt, פקודה רשומה היא פרוצדורה: `CALL command(args) YIELD col1, col2`. ארגומנטים לפי מיקום ממלאים לפי הסדר את הארגומנטים המוצהרים של הפקודה. ראו [פקודות](commands.md).

---

## קריאה {: #read }

### Clauses

| פסוקית | הערות |
|---|---|
| `MATCH`, `OPTIONAL MATCH` | תבניות של צמתים וקשרים עם תוויות, משתנים ומאפיינים בתוך התבנית |
| `WHERE` | אחרי `MATCH`, `OPTIONAL MATCH` או `WITH` |
| `RETURN`, `RETURN DISTINCT` | `*`, מאפיינים, ביטויים וכינויים |
| `WITH` | מעבירה ערכים לחלק הבא של השאילתה, עם `WHERE`, `ORDER BY`, `SKIP` ו-`LIMIT` משלה |
| `ORDER BY`, `SKIP`, `LIMIT` | `ASC` או `DESC` |
| `UNION`, `UNION ALL` | |
| `UNWIND` | הופכת רשימה לשורות |
| `CALL { … }` | תת-שאילתה. התחילו אותה ב-`WITH x` כדי להשתמש במשתנה מהשאילתה החיצונית, והיא רצה פעם אחת לכל שורה |
| `CALL db.labels()`, `db.relationshipTypes()`, `db.propertyKeys()` | מה שהגרף של התפקיד שלכם מחזיק |

### תבניות {: #patterns }

| תבנית | מתאימה ל |
|---|---|
| `(n)` | כל צומת שהתפקיד שלכם רשאי לראות |
| `(n:Label)`, `(n:Domain:Label)` | השורות של טבלה אחת. הוסיפו את התחום כששני תחומים חולקים שם טבלה |
| `(n:Domain)` | השורות של כל טבלה בתחום |
| `(n:A\|B)` | צמתים עם אחת משתי התוויות |
| `(n:Label {prop: value})` | צמתים עם ערך המאפיין הזה |
| `(a)-[:TYPE]->(b)`, `(a)<-[:TYPE]-(b)` | קשר אחד, בכיוון שהחץ מצביע אליו |
| `(a)-[r]->(b)`, `(a)-[r]-(b)` | קשר אחד מכל סוג, בכיוון אחד או בכל כיוון |
| `(a)-[:TYPE*1..5]->(b)` | נתיב של קשר אחד עד חמישה |
| `(a)-[:TYPE*]->(b)`, `[*2..]` | נתיב בלי גבול עליון, עד העומק המרבי (ראו [מגבלות](#limits)) |
| `shortestPath(…)`, `allShortestPaths(…)` | לכל זוג קצוות, נתיב קצר ביותר אחד, או כל הנתיבים באורך הזה (ראו [מגבלות](#limits)). שני הקצוות צריכים תווית |

אפשר לבדוק תווית בביטוי עם `n:Label` או `n IS :Label`.

### ביטויים {: #expressions }

דקדוק הביטויים הוא של openCypher. אפשר להשתמש בפרמטרים (`$name`, והישן יותר `{name}`), בחשבון, בהשוואה, ב-`IN`, `STARTS WITH`, `ENDS WITH`, `CONTAINS`, `=~` לביטויים רגולריים, `IS NULL`, `CASE`, וב-`AND`, `OR`, `XOR` ו-`NOT`. אפשר לכתוב רשימות ומפות, לגשת לפי אינדקס ולחתוך אותן.

| צורה | דוגמה |
|---|---|
| תת-שאילתות | `EXISTS { MATCH … }`, `COUNT { MATCH … }`, `COLLECT { MATCH … RETURN x }` |
| היטל מפה | `n { .name, .* , extra: expr }` |
| הבעת רשימה | `[x IN list WHERE x > 1 \| x * 2]` |
| הבעת תבנית | `[(a)-[:R]->(b) \| b.name]` |
| כמתים | `any`, `all`, `none`, `single`, כמו ב-`any(x IN list WHERE x > 1)` |
| צמצום | `reduce(total = 0, x IN list \| total + x)` |

`RETURN` או `WITH` שמחזיק אגרגט מקבץ לפי הפריטים האחרים שלו.

### פונקציות {: #functions }

| סוג | פונקציות |
|---|---|
| אגרגט | `count`, `sum`, `avg`, `min`, `max`, `collect`, `stDev`, `stDevP`, `percentileCont`, `percentileDisc` |
| גרף | `id`, `elementId`, `labels`, `type`, `keys`, `properties`, `nodes`, `relationships`, `startNode`, `endNode`, `length` |
| רשימה | `size`, `head`, `last`, `tail`, `range`, `reverse`, `isEmpty`, `toStringList`, `toIntegerList`, `toFloatList`, `toBooleanList` |
| מחרוזת | `toLower`, `toUpper`, `trim`, `ltrim`, `rtrim`, `btrim`, `left`, `right`, `substring`, `replace`, `reverse`, `split`, `size`, `normalize` |
| המרה | `toString`, `toInteger`, `toFloat`, `toBoolean`, כל אחת עם צורת `OrNull`, ו-`valueType` |
| מתמטיקה | `abs`, `ceil`, `floor`, `round`, `sign`, `sqrt`, `exp`, `log`, `log10`, `log2`, `rand`, `isNaN`, `e`, `pi` והפונקציות הטריגונומטריות |
| תאריך ושעה | `date`, `datetime`, `localdatetime`, `time`, `localtime`, `duration`, `timestamp`, `date.truncate` ואחיותיה, `duration.between`, `duration.inMonths`, `duration.inDays`, `duration.inSeconds`, `datetime.fromEpoch`, `datetime.fromEpochMillis` |
| אחרות | `coalesce`, `nullIf`, `exists`, `point`, `randomUUID` |

`log` הוא הלוגריתם הטבעי. `substring` סופרת מ-0. פונקציה שאין ב-Cypher נדחית, גם כשלמנוע שמתחת יש פונקציה בשם הזה.

### שמות ומפתחות {: #names-and-keys }

המאפיין של צומת הוא השם המפורסם של העמודה שלו: הכינוי כשיש לעמודה כינוי, ואחרת השם ש-GraphQL ו-SQL קוראים אותה לפיו. אותו שם עובד בכל פסוקית.

קריאה של שם שאינו מאפיין של התווית נותנת null, כמו ב-Neo4j. עמודה שהתפקיד שלכם לא יכול לראות נקראת באותו אופן, בלי סימן לכך שהיא קיימת. כתיבה אליה נדחית עם `<Label> has no property <name>`.

לכל צומת יש מאפיין מובנה אחד, `_id`, שהוא המפתח שלו. במפתח מורכב זו הזהות של הצומת, `Label|v1|v2`, עם כל עמודת מפתח בסדר המפתח ועם `\` לפני כל `|` או `\` שבתוך ערך. אפשר להשתמש ב-`_id` ב-`WHERE`, `RETURN` ו-`ORDER BY`.

`id(n)` הוא דבר אחר: מספר שלם קבוע שאף צומת אחר אינו חולק, לא משנה מה התווית שלו. Bolt שולח את אותו מספר, ואלגוריתם גרף מחזיר אותו כ-`nodeId`. `elementId(n)` הוא המזהה הזה כטקסט.

עמודה שמחזיקה אובייקט היא מפה, ולכן `RETURN n.address` נותן לכם מפה. שדה GraphQL שמצביע על סוג רשום הוא קשר, ומגיעים אליו במעקב אחריו.

### חיפוש טקסט {: #search-text }

אפשר לחפש בתווית לפי טקסט כשלטבלה שלה יש עמודות עם התגית `natural_language` שהתפקיד שלכם קורא בלי מיסוך. `SHOW INDEXES` מפרט כל אינדקס בשמו. אינדקס של צמתים הוא התווית עם התחום שלה, מחוברים ב-`_`, ואחריהם `_fulltext`; לקשרים של junction יש אינדקס בשם `<TYPE>_rel_fulltext`.

```cypher
CALL db.index.fulltext.queryNodes('SalesAnalytics_Orders_fulltext', '+late delivery', {limit: 10})
YIELD node, score
RETURN node, score
```

מחרוזת החיפוש נכתבת כמו ש-Lucene כותב אותה: `+` דורש מילה ו-`-` פוסל מילה. השורות מדורגות לפי משמעות וגם לפי מילת מפתח, הטובות ביותר ראשונות. `db.index.fulltext.queryRelationships` עושה את אותו הדבר לקשרים ומניבה `relationship` ו-`score`. שתיהן מקבלות `skip` ו-`limit`.

---

## כתיבה {: #write }

כתיבת Cypher הולכת לאחד משני מקומות. שינויים בשורות של המודל שלכם נשמרים במקור. כל השאר נשמר ב[סשן הגרף](#graph-session) שלכם, שם רק אתם רואים אותו.

| אתם כותבים | לאן זה הולך |
|---|---|
| `CREATE (n:Customer {name: 'Ada'})`, תווית שנוקבת בטבלה | שורה חדשה במקור |
| `CREATE (n:Note {text: 'call back'})`, תווית שאין במודל | הסשן שלכם |
| `SET n.name = 'Ada'`, עמודה של הטבלה של הצומת | המקור |
| `SET n.score = 7`, מאפיין שאין לטבלה | הסשן שלכם, נשמר לצד הצומת |
| `SET n:Vip` | הסשן שלכם, כסימון על הצומת |
| `CREATE (a)-[:TYPE]->(b)`, סוג ששמור בטבלת junction, בין שני צמתים של המודל | שורת junction חדשה |
| `CREATE (a)-[:NOTED]->(b)`, סוג שאין במודל | הסשן שלכם |

הצהרה אחת יכולה לעשות את שני הדברים. ב-`CREATE (c:Customer {name: 'Ada'})-[:HAS_NOTE]->(:Note {text: 'new'})`, הלקוח הוא שורה במקור והשאר נשאר בסשן שלכם.

### כתיבה לטבלאות שלכם {: #write-to-your-tables }

```cypher
CREATE (n:Customer {name: 'Ada', region: 'East'}) RETURN n

MATCH (n:Customer) WHERE n.region = 'East' SET n.tier = 'gold'

MATCH (n:Customer {name: 'Ada'}) DELETE n

MATCH (c:Customer {name: 'Ada'}), (p:Product) WHERE p.sku IN ['A1', 'A2']
CREATE (c)-[:FAVOURITE {since: 2026}]->(p)
```

אתם צריכים את הזכות `write` והרשאה לפעולה שמכסה את העמודות שאתם כותבים. כללי שורות ומיסוך חלים כמו על כל כתיבה אחרת, והמקור צריך לקבל כתיבות: מקור לקריאה בלבד דוחה אותן.

לקשרים ולמחיקות יש כללים משלהם:

- קשר ששמור בטבלת junction אפשר ליצור, לשנות ולמחוק. הכתיבה הולכת לשורת ה-junction ומנוהלת ככתיבה לאותה טבלה.
- קשר שמגיע ממפתח זר אפשר רק לקרוא. כדי לשנות אותו, קבעו את עמודת המפתח על הצומת שמחזיק אותה.
- `DETACH DELETE` מוחק את השורה ואת שורות ה-junction שמקשרות אותה לאחרות. הוא נדחה כשלצומת יש קשר שמגיע ממפתח זר, כדי ששום שורה אחרת לא תישאר מצביעה על כלום.
- `REMOVE` של עמודה נדחה. השתמשו ב-`SET n.column = null`.

כתיבה גם מנקה את התשובות במטמון שהיא הופכת למיושנות, מרעננת את הרפליקות והטבלאות החמות שתלויות בשורה, ושולחת את אירועי השינוי של הטבלה.

### MERGE

`MERGE` מחפש את התבנית ויוצר אותה כששום דבר לא מתאים. `ON CREATE SET` ו-`ON MATCH SET` רצים במקרה שכל אחד נוקב בו.

```cypher
MERGE (c:Customer {email: 'ada@example.com'})
ON CREATE SET c.name = 'Ada'
ON MATCH SET c.tier = 'gold'
```

החיפוש והיצירה הם שני צעדים. אם שני אנשים מריצים את אותו `MERGE` באותו רגע, שניהם עלולים לא למצוא דבר ושניהם עלולים ליצור שורה. שימו אילוץ ייחודיות על העמודה במקור כשזה חשוב.

---

## סשן גרף {: #graph-session }

יש לכם סשן גרף אחד, משותף לחיבורי ה-Bolt, לבקשות ה-HTTP ולקריאות ה-MCP שלכם. צמתים, קשרים, תוויות ומאפיינים שאתם מוסיפים שם גלויים רק לכם. אתם קוראים אותם לצד נתוני המודל שלכם באותה שאילתה, והמקור לא רואה אותם לעולם.

### יצירת צמתים {: #create-nodes }

תנו לצומת כל תווית שאין במודל, כמה תוויות או אף אחת:

```cypher
CREATE (:Note {text: 'follow up tomorrow'})
CREATE (:Note:Urgent {text: 'call today'})
CREATE ({text: 'no label at all'})
```

גם צומת עם שתי תוויות של המודל הוא שלכם בלבד, כי שום שורה לא יכולה להשתייך לשתי טבלאות. אי אפשר להשתמש בשם של תחום לבדו כתווית. תחומים הם סגורים, ולכן שום דבר בסשן לא יכול להיראות כנתונים מנוהלים.

### יצירת קשרים {: #create-relationships }

לקשר בסשן שלכם יכול להיות כל סוג והוא יכול לחבר כל שני צמתים, שלכם או מהמודל:

```cypher
MATCH (c:Customer {id: 42})
CREATE (c)-[:HAS_NOTE]->(:Note {text: 'call back'})
```

ואז קראו לרוחב שניהם:

```cypher
MATCH (c:Customer)-[:HAS_NOTE]->(n:Note) RETURN c.name, n.text
```

הלקוח נקרא תחת כללי השורות והמיסוך של התפקיד שלכם, כמו תמיד.

### קביעת תוויות ומאפיינים {: #set-labels-and-properties }

`SET n:Label` מוסיף תווית לכל צומת. על צומת של המודל זה סימון בסשן שלכם, ו-`labels(n)` מפרט אותו אחרי התוויות של המודל. `REMOVE n:Label` מסיר אותו.

מאפיין שאין לטבלה נשמר בסשן שלכם לצד הצומת. כל הצהרה מאוחרת יותר קוראת אותו. על צמתים וקשרים שלכם אפשר גם להחליף את כל המאפיינים עם `SET n = {…}` או להוסיף כמה עם `SET n += {…}`.

### מחיקה {: #delete }

`DELETE` מסיר צמתים וקשרים שלכם. צומת שעדיין יש לו קשרים נדחה, כמו ב-Neo4j; `DETACH DELETE` מסיר אותם איתו. אפשר למחוק כמה דברים בבת אחת: `DETACH DELETE n, r`.

אם הצהרה נכשלת, מה שהיא כתבה לסשן שלכם מבוטל. שורה שהיא כבר שמרה במקור נשארת שמורה, והשגיאה אומרת זאת.

### אינדקס למה שאתם מוסיפים {: #index-what-you-add }

סשן גדול נקרא מהר יותר עם אינדקס:

```cypher
CREATE INDEX note_day IF NOT EXISTS FOR (n:Note) ON (n.day)
```

`FOR ()-[r:HAS_NOTE]-() ON (r.day)` יוצר אינדקס למאפיין של קשר. `SHOW INDEXES` מפרט את האינדקסים של הסשן ו-`DROP INDEX note_day` מסיר אחד. האינדקסים האלה מיועדים לתוויות ולסוגים שלכם. תווית של המודל נדחית, כי האינדקסים שלה שייכים למקור.

### לשמור עליו, לשמור אותו או לנקות אותו {: #keep-it-save-it-or-clear-it }

הסשן שלכם נשמר `temp_tables.graph_session_retention_days` ימים אחרי השימוש האחרון בו. הוא מסתיים מוקדם יותר אם אתם מנקים אותו או אם הזכויות שלכם משתנות.

אפשר לשמור אותו כסקריפט Cypher ולהריץ את הסקריפט אחר כך כדי לבנות אותו מחדש. בדף Cypher יש כפתור לכל אחת מהפעולות, ליד הרשימה של מה שהסשן מחזיק. על HTTP:

| בקשה | מה היא עושה |
|---|---|
| `GET /data/cypher/session` | מפרטת את התוויות ואת סוגי הקשרים שיש לכם, עם הספירות שלהם |
| `GET /data/cypher/session/script` | מחזירה את ההצהרות שבנו את הסשן, עם הפרמטרים שלהן ממולאים |
| `DELETE /data/cypher/session` | מנקה אותו |

לקוח MCP יכול לנקות אותו עם כלי. ל-Bolt אין פרוצדורה לזה.

טבלאות זמניות של SQL הן דבר נפרד: כל אחת שייכת לחיבור שלה.

---

## ניתוח גרפים {: #graph-analytics }

אלגוריתמים על גרפים רצים דרך הפרוצדורות של ספריית Graph Data Science של Neo4j, שנקראות עם `CALL` ב-HTTP או ב-Bolt בשמות שלהן ב-Neo4j. הטילו גרף בעל שם, הריצו עליו אלגוריתם, ואז התאימו את התשובה לצמתים שלכם.

| פרוצדורה | מה היא עושה |
| --- | --- |
| [`gds.graph.project.cypher`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project-cypher-legacy/) | מטילה גרף משתי שאילתות Cypher: אחת מחזירה את ה-`id` של כל צומת, והשנייה את ה-`source` וה-`target` של כל קשר |
| [`gds.graph.project`](https://neo4j.com/docs/graph-data-science/current/management-ops/graph-creation/graph-project/) | מטילה את כל הצמתים של התוויות שציינתם ואת הקשרים מהסוגים שציינתם ביניהם. כתבו תווית של המודל עם התחום שלה, כמו `'PetStore:Pets'`. גם תוויות וסוגים מסשן הגרף שלכם עובדים, לבדם או לצד אלה של המודל, ו-`'*'` לוקח הכול |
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
| `gds.<algorithm>.write` | מריצה אחד מהאלגוריתמים מ-`gds.pageRank` עד `gds.kcore` ושומרת את התוצאה של כל צומת כמאפיין על הצומת, בסשן הגרף שלכם. `gds.pageRank.write` ו-`gds.louvain.write` הן שתיים מהן |
| `gds.util.asNode` | מחזירה את הצומת ש-`nodeId` מייצג |
| `gds.util.asNodes` | מחזירה את הצמתים שרשימה של ערכי `nodeId` מייצגת, לפי סדר הרשימה |

לכל אלגוריתם שלושת המצבים האלה. `gds.pageRank.stream` מחזירה שורה לכל צומת, `gds.pageRank.stats` מחזירה סיכום של הריצה, ו-`gds.pageRank.mutate` שומרת את התוצאה כמאפיין בגרף המוטל. לאלגוריתמים מ-`gds.pageRank` עד `gds.kcore`, שמחזירים ערך אחד לכל צומת, יש מצב רביעי: `write`, כמו ב-`gds.pageRank.write`, שומר את התוצאה כמאפיין על הצמתים עצמם, בתוך [סשן הגרף](#graph-session) שלכם. הוא מחזיר את העמודות של `mutate`, עם `writeMillis` במקום `mutateMillis`. `gds.leiden`, `gds.triangleCount`, `gds.localClusteringCoefficient`, `gds.kcore` ו-`gds.spanningTree` פועלות רק על קשרים לא מכוונים, כמו ב-Neo4j: הטילו אותם עם `gds.graph.project` ו-`{orientation: 'UNDIRECTED'}`. פרוצדורת GDS שאינה בטבלה נדחית.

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

## מגבלות {: #limits }

**נתיב בלי גבול נעצר בעומק המרבי.** תבנית בלי גבול עליון (`[*]`, `[*2..]` או `shortestPath` בלי גבול) הולכת עד 1,000 קשרים כברירת מחדל. שום נתיב לא משתמש בקשר פעמיים, ולכן ברוב הנתונים ההליכה מסתיימת הרבה לפני כן. הליכה שמגיעה למרב ויכלה להמשיך נכשלת עם `variable-length path exceeded the maximum depth 1000`; לעולם לא תקבלו תשובה שנחתכה בשקט. כתבו גבול עליון, כמו `[*..10]`, כשאתם יודעים כמה עמוקים הנתונים שלכם.

מפעיל קובע את המרב עם `server.limits.graph_depth_limit`, או עם משתנה הסביבה `PROVISA_GRAPH_DEPTH_LIMIT`. הוא נכנס לתוקף בשאילתה הבאה, ונתיבי המאפיינים של SPARQL חולקים אותו.

```yaml
server:
  limits:
    graph_depth_limit: 200
```

**נתיב קצר ביותר הוא הקצר ביותר שהנתונים שלכם מחזיקים.** לכל זוג קצוות, `shortestPath` נותן נתיב אחד עם מספר הקשרים הקטן ביותר, ו-`allShortestPaths` נותן את כל הנתיבים באורך הזה. גבול תחתון (`[*2..5]`) או `WHERE` על הנתיב (`length(p) >= 2`) מתקיים קודם, והתשובה היא הנתיב הקצר ביותר שמקיים אותו. בין שתי תוויות נסרק כל מסלול במודל שלכם בתוך מגבלת הצעדים, ולכן שני זוגות יכולים להיות מחוברים דרך סוגי קשר שונים. שני קשרים בין אותם צמתים הם שני נתיבים: `allShortestPaths` מחזיר שורה לכל אחד.

**לחיפוש של נתיב קצר ביותר יש מגבלת גודל.** משפט אחד יכול להחזיק 180 קריאות, וחיפוש בין שתי תוויות שצריך יותר מתקדם רק מספר צעדים שהן מספיקות לו. אם נתיב ארוך יותר עדיין יכול להתקיים, השאילתה נכשלת עם `variable-length path exceeded the maximum depth N`, כש-N הוא מספר הצעדים שנסרקו. שאילתה שלא יכולה לדווח על כך, כמו שאילתה עם `ORDER BY` או חיפוש בתוך `CALL { }`, נדחית לפני שהיא רצה. כתבו מגבלת צעדים (`[*..4]`) או נקבו בסוגי הקשר כדי לחפש פחות.

**נתיב קצר ביותר בין שתי תוויות צריך מפתחות לא ממוסכים.** החיפוש מחבר כל צעד לבא אחריו לפי המפתחות הראשיים של הצמתים. תפקיד שקורא אחד מהמפתחות האלה ממוסך נדחה עם `V005`, חוץ מהמקרה שבו למודל יש מסלול יחיד בין שתי התוויות והוא נותן לכל זוג לכל היותר נתיב אחד.

**`shortestPath` נמצא ב-`MATCH`.** כתבו `MATCH p = shortestPath((a:Person)-[:KNOWS*..5]->(b:Person)) RETURN length(p)`. אי אפשר לקרוא לו בתוך `RETURN` או `WHERE`.

**לקשר של מפתח זר אין מאפיינים.** `r.since` על קשר כזה הוא null. רשמו טבלת junction כשלקישור עצמו יש מה לומר. העמודות האחרות שלה הופכות למאפיינים של הקשר, ו-`WHERE` על אחת מהן מצמצם אחרי אילו קשרים עוקבים.

**אי אפשר לחשב תוויות וסוגים.** תבנית כמו `(n:$label)` נדחית; כתבו את התווית בשאילתה.
