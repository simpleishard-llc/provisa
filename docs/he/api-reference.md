# מדריך API {: #api-reference }

## סקירה כללית {: #overview }

Provisa חושפת נקודות קצה REST תחת שתי קידומות: `/data` לביצוע שאילתות ולבדיקת Schema (Introspection), ו-`/admin` לניהול תצורה. רוב נקודות הקצה של הנתונים דורשות מזהה תפקיד (Role). פעולות תצורת ניהול משתמשות ב-API של Strawberry GraphQL בכתובת `/admin/graphql`.

---

## אימות (Authentication) {: #authentication }

כאשר `auth.provider` מוגדר ב-`provisa.yaml`, כל נקודות הקצה מלבד `/health` ו-`/setup/status` דורשות כותרת `Authorization: Bearer <token>`.

ללא תצורת אימות, השרת פועל במצב פיתוח (dev mode). כל בקשה מטופלת כזהות `anonymous`, המשויכת לכל התפקידים המוגדרים עם גישת Wildcard לתחומים.

**התחברות (`POST /auth/login`)** מסופקת על-ידי ספק האימות הפעיל כאשר `provider: basic` מוגדר. פורמט ההרשאות והתגובה תלויים בספק.

**בדיקת זהות (Introspection):**

```http
GET /auth/me
```

מחזיר את מזהה המשתמש המאומת, אימייל, שם תצוגה, חברויות ארגון, ושיוכי תפקיד. במצב פיתוח מחזיר `dev_mode: true` עם כל מזהי התפקידים רשומים.

```http
GET /auth/provider-type
```

מחזיר `{"provider": "<name>"}` או `{"provider": null}` כאשר האימות אינו מוגדר.

---

## נקודות קצה של נתונים (Data Endpoints) {: #data-endpoints }

### `POST /data/graphql`

ביצוע שאילתת או מוטציית GraphQL.

**גוף הבקשה:**

```json
{
  "query": "{ orders(where: {region: {eq: \"us\"}}) { id amount } }",
  "variables": {},
  "role": "org_admin",
  "extensions": {}
}
```

**מסננים.** `where` של שדה מקבל תנאי אחד לכל עמודה, כל אחד עם האופרטורים שלו: `eq`, `neq`, `in`, `is_null`, ובטיפוסים סדורים `gt`, `gte`, `lt`, `lte`, ובטקסט `like` ו-`ilike` (`like` בלי רגישות לאותיות). תנאים באובייקט אחד חייבים להתקיים כולם. `_and` ו-`_or` מקבלים רשימה של אובייקטי where, שכולם או אחד מהם חייב להתקיים; `_not` מקבל אובייקט where אחד, ושומר את השורות שהוא אינו מתקיים עבורן. `_not` הוא NOT של SQL: השוואה עם ערך null אינה אמת ואינה שקר, ולכן `{_not: {name: {eq: "x"}}}` אינו שומר שורה שה-`name` שלה הוא null. שם של קשר מקבל אובייקט where עבור השורות הקשורות. עמודה ממוסכת אינה ניתנת לסינון, בתוך `_not` כמו בכל מקום אחר.

בקשה רצה בתפקיד הפועל שלה: התפקיד של המשתמש המאומת, או, במצב פיתוח (ללא אימות), הכותרת `X-Provisa-Role`, ובהיעדרה `org_admin`. השדה `role` בגוף אינו בוחר תפקיד. כשהוא קיים, הוא חייב להתאים לתפקיד הפועל; ערך אחר מחזיר `400` עם הקוד `data.role_mismatch`, שנוקב בשני התפקידים. אותו כלל חל על `POST /data/sql`, `POST /data/query` ו-`POST /query/nl`.

**GraphQL על גבי HTTP.** נקודת הקצה פועלת לפי מפרט GraphQL-over-HTTP. היא עונה גם על `GET /data/graphql`, עם `query`, `operationName`, `variables` ו-`extensions` מקודדים ב-URL (`variables` ו-`extensions` כמחרוזות JSON); מוטציה שנשלחת ב-`GET` מחזירה `405`. בקשה שה-`Accept` שלה מציין את `application/graphql-response+json` לפני `application/json` נענית בסוג המדיה הזה; כל בקשה אחרת נענית ב-`application/json`. בקשה שאינה בקשת GraphQL מחזירה `400`: אין גוף, הגוף אינו אובייקט JSON, או פרמטר מסוג JSON שגוי (`query` ו-`operationName` הם מחרוזות, `variables` ו-`extensions` הם אובייקטים). מסמך שלא ניתן לנתח או לאמת, או שהמשתנים שלו לא ניתנים להמרה, נענה עם ה-`errors` שלו וללא `data`: סטטוס `200` תחת `application/json`, ו-`400` תחת `application/graphql-response+json` או כאשר `Accept` מבקש פורמט קובץ כמו CSV.

השדה `extensions` תומך בפרוטוקול Automatic Persisted Query (APQ):

```json
{
  "extensions": {"persistedQuery": {"sha256Hash": "<sha256-of-query>"}}
}
```

**כותרות:**

- `X-Provisa-Role` — התפקיד שבו לפעול (מצב פיתוח); עם אימות — בקשת תפקיד שמכובדת רק אם התפקיד מוקצה למשתמש
- `Accept` — פורמט תגובה (ראו משא-ומתן תוכן)
- `Authorization` — `Bearer <token>` כאשר האימות פעיל
- `X-Provisa-Redirect-Format` — הפורמט של הקובץ המופנה, לפי שם או סוג MIME; כשהוא נשלח בלי סף, הוא כופה הפניה בכל גודל
- `X-Provisa-Redirect-Threshold` — מספר השורות שמעליו תוצאה זו מופנית; אינו דורש כותרת נוספת, ואינו יכול להיות גבוה מהסף של המפעיל
- `X-Provisa-Redirect` — `true` לכפיית הפניה ללא תנאי

**מטמון תגובות:** הצטרפות לפי בקשה באמצעות הנחיית הפעולה `@cached` (`query @cached(ttl: 60) { ... }`, `ttl` אופציונלי); אותה הנחיה חלה על GraphQL הנשלח דרך Arrow Flight. Cypher מצטרף בשורה `// @provisa cache=true` או `// @provisa cache_ttl=N`, SPARQL (`/data/sparql`) בשורה `# @provisa cache=true` או `# @provisa cache_ttl=N`, ו-gRPC במטא-נתוני הקריאה `x-provisa-cache: true` או `x-provisa-cache-ttl: N`. בלעדיה הבקשה אינה קוראת ממטמון התגובות ואינה כותבת אליו. כותרת התגובה `X-Provisa-Cache` מדווחת `HIT` או `MISS`. ראו [מטמון](configuration.md#per-request-opt-in).

#### כותרות בקשה למטמון התגובות {: #response-cache-request-headers }

`/data/graphql`, `/data/cypher`, ה-Neo4j Query API (`/db/{database}/query/v2`), `/data/rest` ו-`/data/jsonapi` מקבלים את ההצטרפות גם ככותרת בקשה. כל אחת מהצורות שלהלן מתנהגת כמו `@cached(ttl: N)`:

| כותרת | שווה ערך ל |
| --- | --- |
| `Cache-Control: max-age=N` / `Cache-Control: max-stale=N` | `@cached(ttl: N)` |
| `Cache-Control: max-stale` (ללא ערך) | `@cached` (ה-TTL של המפעיל) |
| `Cache-Control: no-cache` / `no-store` | ללא מטמון, כמו אי-שליחת דבר |
| `x-provisa-cache: true` | `@cached` |
| `x-provisa-cache-ttl: N` | `@cached(ttl: N)` |

בקשה ללא אחת מהכותרות האלה וללא רמז בטקסט שלה אינה נשמרת במטמון, אף ש-cache רגיל של HTTP שומר כברירת מחדל. הגדרות המטמון של המפעיל עדיין חלות כמו ב-`@cached`: כותרת לעולם אינה הופכת קריאה לטרייה יותר ממה שההגדרות מתירות, ולעולם אינה נדחית בשל בקשת `ttl` ארוך יותר. הנחיות `Cache-Control` אחרות (`no-transform`, `min-fresh`, ...) מתעלמים מהן, כפי ש-RFC 9111 דורש ממטמון.

בקשה יכולה לציין את ההצטרפות יותר מפעם אחת: בטקסט שלה ובכותרת, או בשתי כותרות. אם הן מסכימות, הבקשה נשמרת במטמון פעם אחת כפי שנתבקש. אם הן סותרות (למשל `@cached(ttl: 60)` עם `Cache-Control: max-age=5`, או `x-provisa-cache-ttl: 10` עם `Cache-Control: max-age=20`), הבקשה נכשלת עם `400` והקוד `data.invalid_cache_control`, ומציינת כל צורה שנשלחה. ערך `N` שאינו מספר שלם של שניות נכשל באותו אופן. אף צורה אינה מועדפת על האחרת.

```bash
curl -H 'Cache-Control: max-age=120' -H 'X-Provisa-Role: analyst' \
  'http://localhost:8001/data/rest/sales/orders?limit=10'
```

**תגובה (JSON מוטבע):**

```json
{
  "data": {
    "orders": [
      {"id": 1, "amount": 99.99}
    ]
  }
}
```

**תגובה (הפניה):**

```json
{
  "data": {"orders": null},
  "redirect": {
    "redirect_url": "https://...",
    "row_count": 50000,
    "expires_in": 3600,
    "content_type": "application/vnd.apache.parquet"
  }
}
```

**תגובה (הפניה ב-Multi-Root):**

```json
{
  "data": {
    "orders": null,
    "customers": null
  },
  "redirects": {
    "orders": {
      "redirect_url": "https://...",
      "row_count": 50000,
      "expires_in": 3600,
      "content_type": "application/vnd.apache.parquet"
    },
    "customers": {
      "redirect_url": "https://...",
      "row_count": 10000,
      "expires_in": 3600,
      "content_type": "application/vnd.apache.parquet"
    }
  }
}
```

תשובת Multi-Root מוזרמת מוטבעת בכל גודל של השדות שלה, אלא אם הבקשה מבקשת הפניה. במקרה כזה המפתח `redirects` (רבים) ממפה שמות שדות למידע הפניה.

**כותרות מטמון:**

- `X-Provisa-Cache: HIT|MISS`
- `X-Provisa-Cache-Age: <seconds>` (ב-HIT)

**יכולות נדרשות:** `QUERY_DEVELOPMENT` לכל הבקשות כולל Introspection.

---

### משא-ומתן תוכן (Content Negotiation) {: #content-negotiation }

| כותרת Accept | פורמט |
| --- | --- |
| `application/json` | JSON (ברירת מחדל) |
| `application/x-ndjson` | JSON מופרד-שורות (Newline-delimited) |
| `text/csv` | CSV |
| `application/vnd.apache.parquet` | Parquet |
| `application/vnd.apache.arrow.stream` | Arrow IPC |

---

### הפניה (Redirect) {: #redirect }

תוצאה נכתבת ל-S3, ומוחזרת כתובת URL חתומה מראש (Presigned), בארבעה מקרים:

- יש בה יותר שורות מהסף שהגדיר המפעיל;
- יש בה יותר שורות מהסף שהבקשה נוקבת בו, באמצעות `X-Provisa-Redirect-Threshold: N` או הנחיית ה-GraphQL ‏`@redirect(threshold: N)`;
- הבקשה נוקבת בפורמט ולא בסף, באמצעות `X-Provisa-Redirect-Format` או `@redirect(format: ...)`, בכל גודל;
- הבקשה שולחת `X-Provisa-Redirect: true`, בכל גודל.

כשיש גם פורמט וגם סף, הסף מכריע והפורמט אומר כיצד הקובץ נכתב. תוצאה שאינה עוברת את הסף של הבקשה עצמה נענית מוטבעת. `X-Provisa-Redirect: true` יחד עם סף מפנה בכל גודל. סף גבוה מזה של המפעיל נדחה עם HTTP 403.

הסף של המפעיל אינו חל על תשובת JSON של GraphQL דרך HTTP. היא מוזרמת מוטבעת בכל גודל, אלא אם הבקשה מבקשת הפניה באחת משלוש הדרכים האחרות. ראו [התאמת גודל Redis לתשובות GraphQL גדולות](configuration.md#size-redis-for-large-graphql-answers).

| פורמט הפניה | נכתב על-ידי | זיכרון |
| --- | --- | --- |
| `application/vnd.apache.parquet` | CTAS פדרטיבי | ללא — הנתונים לעולם אינם עוברים דרך Provisa |
| `application/x-orc` | CTAS פדרטיבי | ללא — הנתונים לעולם אינם עוברים דרך Provisa |
| `application/json` | Provisa | תלוי-זיכרון |
| `application/x-ndjson` | Provisa | תלוי-זיכרון |
| `text/csv` | Provisa | תלוי-זיכרון |
| `application/vnd.apache.arrow.stream` | Provisa | תלוי-זיכרון |

לייצוא אנליטי גדול, השתמשו בהפניה ל-Parquet או ל-ORC. מנוע הפדרציה כותב ישירות ל-S3 במקביל, ושום נתון לא עובר דרך Provisa.

```yaml
X-Provisa-Redirect-Format: application/vnd.apache.parquet
X-Provisa-Redirect-Threshold: 1000
```

---

### `POST /data/sql`

ביצוע SQL גולמי דרך Pipeline הממשל בשלב 2.

**גוף הבקשה:**

```json
{
  "sql": "SELECT id, amount FROM orders WHERE region = 'us'",
  "role": "org_admin"
}
```

`params` (אופציונלי) נושא את הערכים של מצייני המקום `$1…$n` של ההצהרה, לפי הסדר, בנפרד מהטקסט שלה:

```json
{
  "sql": "SELECT id, amount FROM orders WHERE region = $1 AND amount > $2",
  "params": ["us", 100]
}
```

הערכים נקשרים כשההצהרה רצה, על ידי המנוע או הדרייבר של המקור, ולעולם לא נכתבים לתוך ההצהרה, כך שערך לא יכול לשנות מה ההצהרה היא. הם הולכים עם הצהרה אחת בדיוק שמצייני המקום שלה ממספרים אותם בדיוק. אצווה של הצהרות, מציין מקום בלי ערך או ערך שאף מציין מקום לא מקבל נדחים עם `400` והקוד `data.sql_parameters_do_not_fit`, לפני שההצהרה מנוהלת או רצה. הצהרה בלי מצייני מקום נשלחת בלי `params`, כמו קודם.

**יכולות נדרשות:** `QUERY_DEVELOPMENT`.

הפרות ממשל ב-`POST /data/sql` מחזירות HTTP 403.

**תגובה:** אותו פורמט כמו `/data/graphql` (שורות JSON כברירת מחדל, לפי משא-ומתן תוכן דרך `Accept`).

---

### `POST /data/sql/search_text`

מחפש בעמודות הטקסט שהקורא רשאי לקרוא, ומוסר את התוצאות של כל מסד נתונים ברגע שהוא מסיים. זו אותה קריאה כמו `SELECT * FROM provisa.search_text(...)` שנשלחת ל-`POST /data/sql`, עם אותן זכויות, מסכות, כללי שורות, אישור ורשומת ביקורת. הצורה ההיא נותנת במקום זאת תשובה סופית מדורגת אחת.

**גוף הבקשה:**

```json
{
  "question": "late payment",
  "k": 10,
  "domains": "sales,support",
  "tables": "",
  "role": "org_admin"
}
```

רק `question` נדרש. `k` הוא כמה תוצאות לבקש מכל מסד נתונים (10 כשהוא מושמט). `domains` ו-`tables` הם שמות מופרדים בפסיקים שמצמצמים את החיפוש. הכותרת `X-Provisa-Role` בוחרת את התפקיד כמו ב-`POST /data/sql`.

**תשובה.** `text/event-stream`, הודעת JSON אחת בכל שורת `data:`. השדה `type` אומר איזו הודעה זו.

| `type` | מתי | שדות אחרים |
| --- | --- | --- |
| `start` | ראשונה | `sources`: מסדי הנתונים שמחפשים בהם. `rows`: העמודות שאי אפשר לחפש בהן, כל אחת עם הסיבה |
| `source` | פעם אחת לכל מסד נתונים, לפי סדר הסיום | `source`: מסד הנתונים. `rows`: התוצאות הטובות ביותר שלו, ואחריהן העמודות שלו שלא חיפשו בהן. `remaining`: מסדי הנתונים שעדיין מחפשים בהם |
| `done` | אחרונה, כשהחיפוש הושלם | אין |
| `error` | אחרונה, כשהחיפוש נכשל אחרי שהתחיל | `detail`, `code` (`null` כשאין לשגיאה קוד) ו-`params` |

```text
data: {"type":"start","sources":["PostgreSQL 1","PostgreSQL 2",null],"rows":[]}

data: {"type":"source","source":"PostgreSQL 2","rows":[{"domain":"sales","table":"notes","column":"body","row_key":"7","snippet":"Their late payment was waived","score":0.91,"ranked_by":"meaning+keyword","mentions":"[]","not_searched":null}],"remaining":["PostgreSQL 1",null]}

data: {"type":"done"}
```

לשורה יש העמודות ש-`provisa.search_text` מחזירה; `mentions` הוא מערך JSON כטקסט. `not_searched` הוא `null` בתוצאה. בעמודה שלא חיפשו בה הוא מחזיק את הסיבה, ולצידו מלאים רק `domain`, `table` ו-`column`.

- **שמות.** מסד נתונים נקרא לפי התווית של הסוג או המותג שלו בבורר המקורות, כמו `PostgreSQL` או `GitHub`. כשחיפוש מכסה שניים דומים הם ממוספרים, ושם מייצג את אותו מסד נתונים בכל הודעה של אותו חיפוש. `Provisa` הוא הטבלאות והתצוגות של Provisa עצמה. `null` הוא ספריית העיון, שנחשבת מסד נתונים אחד. מזהי מקורות לא נשלחים לעולם.
- **מסדי נתונים שנדחו.** מסד נתונים שכל קריאה ממנו נדחית לתפקיד אינו מופיע ברשימה, והמספור לא מסגיר אותו. מסד שנדחה אחרי שהחיפוש התחיל לא מקבל הודעת `source` ונעלם מה-`remaining` הבא.
- **מסדי נתונים איטיים או כושלים.** אף אחד מהם לא מכשיל את החיפוש. עמודה שמסד הנתונים שלה ענה בשגיאה, או לא ענה בזמן, נמצאת ב-`rows` של אותו מסד עם הסיבה. החיפוש מסתיים ב-`error` כששום מסד נתונים לא ענה.
- **מילות מפתח.** כל מילה באנגלית בשאלה מחופשת גם בכל צורה שהמילון נותן לה: `deliveries` מוצאת `delivery`, `paid` מוצאת `paying`, `went` מוצאת `goes`. שורה מקבלת ניקוד לפי המילים השלמות שהיא מחזיקה שהן אחת מהצורות האלה. מילים לא מקוצצות לשורש, ולכן שם עצם ופועל שהם מילים נפרדות במילון לא מוצאים זה את זה לפי מילת מפתח: `deliveries` לא מוצאת `delivered`. מילה שאינה במילון, כמו שם, קוד או מילה בשפה אחרת, מחופשת כפי שהוקלדה.
- **דירוג.** התוצאות של כל מסד נתונים מדורגות זו מול זו. סדרו את התוצאות של כמה מסדי נתונים לפי `score`.
- **מגבלת זמן.** החיפוש רץ עד סמוך לפקיעת הזמן של הבקשה שלו, ואז נוקב במה שלא הסתיים.
- **ביטול.** סגרו את הבקשה. הצהרות שעדיין רצות מבוטלות דרך הדרייברים שלהן. [לשלושה דרייברים אין ביטול](engines.md#statements-that-cannot-be-cancelled).

קריאה שנדחית לפני ההודעה הראשונה היא שגיאת HTTP רגילה. הטקסט של הודעת `error` מושחר כמו זה של שגיאת HTTP.

---

### `POST /data/query`

נקודת קצה אחת לכל שפות השאילתה. היא מקבלת GraphQL, SQL או Cypher ומזהה מה קיבלה.

שאילתות Cypher יכולות להישלח גם לנקודת הקצה הייעודית `POST /data/cypher`.

**גוף הבקשה:**

```json
{
  "query": "{ orders { id } }",
  "variables": {},
  "role": "org_admin"
}
```

`variables` מכיל את המשתנים של שאילתת GraphQL, או את הפרמטרים של שאילתת Cypher לפי שם, בלי ה-`$`. `POST /data/cypher` מקבל אותם באותה דרך. בשתי נקודות הקצה, בקשת Cypher ששולחת `params` נדחית עם `400` והקוד `cypher.refused`.

מחזיר `{"data": ...}` עבור GraphQL, `{"columns": [...], "rows": [...]}` עבור SQL ו-Cypher.

הכותרות `X-Provisa-Redirect`, `X-Provisa-Redirect-Format` ו-`X-Provisa-Redirect-Threshold` חלות על שלושתם. ראו [הפניה (Redirect)](#redirect).

---

### `POST /data/sql/explain`

הסבר (Explain) או ניתוח (Analyze) של הצהרת SQL דרך ה-Pipeline המְמוּשְל.

נקודת הקצה עוטפת את ה-SQL ה**מנוהל** בתחביר ה-EXPLAIN של הניב: ההצהרה שבאמת רצה תחת התפקיד של הקורא, אחרי RLS ומיסוך. כך התוכנית שאתם רואים היא של הגרסה המורשית של השאילתה, לא של הקלט הגולמי.

**גוף הבקשה:**

```json
{
  "sql": "SELECT id, amount FROM orders",
  "role": "org_admin",
  "analyze": false
}
```

הגדירו `analyze: true` להרצת EXPLAIN ANALYZE. השאילתה מתבצעת והתוכנית נושאת ספירות שורות ותזמונים אמיתיים. לא כל דיאלקט תומך ב-ANALYZE; ראו הטבלה ב-[תוכניות שאילתה וסטטיסטיקות](engines.md#query-plans-and-statistics).

**תגובה:** `{"plan": "<plan text or JSON>", "dialect": "trino", "analyzed": false}`

`400` כאשר לדיאלקט אין תמיכת EXPLAIN, או כאשר `analyze: true` מתבקש בדיאלקט שאינו תומך בכך (למשל SQLite).

---

### `GET /data/engine/state`

מחזיר את המצב הנוכחי של Shard המנוע ללא הערתו (Waking).

הממשק מתשאל את נקודת הקצה הזו כדי להציג באנר הפעלה בזמן שהמנוע עולה מקור. היא אף פעם לא מעירה את המנוע, ולכן התשאול בטוח ולא נחשב כפעילות עבור מנגנון הכיבוי בזמן חוסר פעילות.

**תגובה:**

```json
{"state": "ready"}
```

ערכים אפשריים:

| מצב | משמעות |
| --- | --- |
| `always-on` | Desktop, מתארח עצמי (Self-Hosted), או Coordinator עצמאי — ללא ניהול מחזור חיים |
| `ready` | ה-Shard פעיל ומקבל שאילתות |
| `starting` | עלייה בקור בתהליך |
| `stopped` | ה-Shard סולם לאפס (Scaled to Zero) |

---

### `POST /data/engine/prewarm`

הפעלת הערת מנוע ללא הרצת שאילתה.

מחזיר `202 Accepted` מיד, וההערה רצה ברקע. השתמשו בזה כשאתם רוצים שהמנוע יהיה מוכן לפני שהשאילתה הראשונה מגיעה, למשל ממתזמן שמריץ שאילתות כמה דקות אחר כך.

**תגובה:** `202 Accepted`, גוף `{"started": true}`

---

### `GET /data/rest/{domain_id}/{table_name}`

נקודת קצה REST פשוטה, נוצרת אוטומטית עבור כל טבלה רשומה. מחרוזת השאילתה ממופה לארגומנטים של GraphQL והבקשה מהודרת ומתבצעת דרך אותו Pipeline (RLS, מיסוך, ניתוב) כמו GraphQL.

**פרמטרי שאילתה:**

- `limit` — מספר שורות מרבי (≥ 1)
- `offset` — דילוג שורות (≥ 0)
- `fields` — שמות שדות מופרדים בפסיקים בכתיב של סכמת GraphQL, ב-camelCase תחת מוסכמת השמות ברירת המחדל, למשל `?fields=orderId,amount` (ברירת מחדל: כל השדות הסקלריים). שמות השדות ב-`filter` וב-`orderBy` עוקבים אחר אותו כתיב. JSON:API מקבל במקום זאת את שם העמודה הפיזי (`fields[orders]=order_id`).
- `filter` — מערך JSON של אובייקטי סינון `{"field", "comparator", "value"}`. ערך נקרא לפי סוג העמודה שלו, כך ש-`"100"` בעמודה מספרית מושווה כ-100; ערך שסוג העמודה אינו יכול להכיל מחזיר `400`.
- `where` — תנאי שלם כאובייקט JSON אחד, במבנה של הארגומנט `where` ב-GraphQL: `_and`, `_or`, `_not`, כל אופרטור, והתנאי של קשר עצמו, למשל `?where={"_or":[{"region":{"eq":"EU"}},{"customer":{"name":{"like":"A%"}}}]}`. השמות הם בכתיב של GraphQL. בקשה נותנת `filter` או `where`; שניהם יחד מחזירים `400`.
- `orderBy` — מערך JSON של אובייקטי מיון `{"field", "direction"}`. `direction` הוא אחד מששת הערכים של [פורמט `orderBy`](#orderby-argument-format). `field` יכול להיות נתיב נקודות דרך קשר ליחיד (`customer.name`); עם `groupBy` הוא יכול להיות `aggregate.count` או `aggregate.<function>.<field>`.
- `fieldArgs` — הארגומנטים של השדות הנקראים, כאובייקט JSON אחד לפי נתיב הנקודות של השדה, למשל `?fields=id,lines.sku&fieldArgs={"lines":{"order_by":[{"sku":"asc"}],"limit":2}}`. המפתח `""` הוא הטבלה עצמה, והוא מקבל את הארגומנטים שאין להם פרמטר משלהם, כמו `distinct_on` או `having`. נתיב שהבקשה אינה קוראת מחזיר `400`.
- `params` — הפרמטרים של הטבלה כאובייקט JSON אחד לפי שם פרמטר, למשל `?params={"region":"EU"}`. לטבלה שנרשמה מעל API, או לטבלת שאילתה, יש פרמטר לכל קלט שהמקור שלה מקבל. קריאה שחסר בה פרמטר חובה מחזירה `400` ומציינת את שמו, וכך גם שם שאין לטבלה פרמטר בשמו. כל ערך נבדק מול סוג הפרמטר שלו.

ערכי סינון וערכי פרמטרים נשלחים כמשתנים לצד טקסט ה-GraphQL שנקודת הקצה בונה, ולכן ערך שמכיל מירכאות מושווה כפי שנכתב.

התפקיד המאומת נדרש; בקשות לא מאומתות מחזירות `401`. מפרט OpenAPI עבור נתיבים אלה מוגש בכתובת `GET /data/rest/openapi.json` עם Swagger UI בכתובת `GET /data/rest/docs`.

**מטמון תגובות:** הצטרפות באמצעות כותרת בקשה, `Cache-Control: max-age=N` או `x-provisa-cache: true` (ראו [כותרות בקשה למטמון התגובות](#response-cache-request-headers)). כל תגובה נושאת `X-Provisa-Cache: HIT|MISS`, ובפגיעה גם `X-Provisa-Cache-Age`.

#### חוקר OpenAPI / Swagger UI {: #openapi-swagger-ui-explorer }

עמוד סייר ה-OpenAPI (`/app/openapi`) מטמיע את Swagger UI ב-iframe מבודד. המפרט מוגבל לתפקיד, כך שמופיעות רק טבלאות ועמודות שהתפקיד הנוכחי יכול לראות, ובורר התחום יכול לצמצם אותו עוד. הממשק עובר בעצמו בין ערכת נושא בהירה לכהה.

העמוד טוען את ה-HTML של המפרט עם `fetch()` במקום `src` ישיר של iframe. כך הבקשה נושאת את טוקן ה-bearer של הסשן, והבקשות היחסיות של Swagger UI נפתרות מול אותו מקור.

כשהעמוד נפתח מקישור NL "פתיחה ב-OpenAPI", או מ"הצגה ב-OpenAPI" בחלונית Provisa של עמוד GraphQL, הוא פורש את נקודת הקצה של היעד, ממלא את פרמטרי השאילתה מה-URL שנמסר לו (למשל `aggregate`, `groupBy`) ולוחץ על Execute, תוך תשאול ה-DOM כדי שכל שלב יסתיים לפני שהבא מתחיל.

---

### `GET /data/jsonapi/{domain_id}/{table_name}`

נקודת קצה תואמת [JSON:API](https://jsonapi.org) הנוצרת אוטומטית עבור כל טבלה רשומה. אותה אבטחה ברמת שורה, מיסוך, וניתוב כמו GraphQL.

**כותרת `Accept`:** חייבת לכלול `application/vnd.api+json` (סוג המדיה של JSON:API) אחרת הבקשה מחזירה `406`.

**פרמטרי שאילתה:**

- `fields[<type>]` — קבוצות שדות דלילות, למשל `?fields[orders]=amount`. השמות הם שמות העמודות הפיזיים, למשל `fields[orders]=order_id`, כמו ב-`filter[...]`, ב-`sort` ובמפתחות התכונות המוחזרות. REST מקבל במקום זאת את כתיב ה-GraphQL (`fields=orderId`).
- `filter[<col>]` / `filter[<col>][<op>]` — למשל `?filter[region]=US`, `?filter[amount][gt]=100`. ערך נקרא לפי סוג העמודה שלו; ערך שהסוג אינו יכול להכיל מחזיר `400`.
- `filter` — תנאי שלם כאובייקט JSON אחד, כמו `where` בנקודת הקצה של REST, בשמות פיזיים: `?filter={"_or":[{"region":{"eq":"EU"}},{"order_total":{"gt":100}}]}`.
- `params` — הפרמטרים של הטבלה כאובייקט JSON אחד לפי שם פרמטר, למשל `?params={"region":"EU"}`, כמו בנקודת הקצה של REST. פרמטר חובה חסר מחזיר `400` ומציין את שמו; שם לא מוכר או ערך מסוג שגוי מחזיר `400` עם `source.parameter` שערכו `params`. קישורי העימוד שומרים על הפרמטר.
- `sort` — מופרד בפסיק, קידומת `-` לסדר יורד, למשל `?sort=-created_at,amount`. מפתח יכול להיות נתיב נקודות דרך קשר ליחיד (`customer.name`) ויכול להסתיים ב-`:nulls_first` או ב-`:nulls_last`. עם `groupBy` הוא יכול להיות `aggregate.count` או `aggregate.<function>.<column>`.
- `page[number]` / `page[size]` — עימוד (Pagination)
- `page[offset]` — השורות שמדלגים עליהן לפני העמוד הראשון, להתחלה שאינה כפולה של `page[size]`
- `fieldArgs` — הארגומנטים של השדות הנקראים, כמו בנקודת הקצה של REST, בשמות פיזיים
- `page[total]` — `true` סופר את השורות שתואמות למסנן ומחזיר `meta.total` ו-`links.last`. בלעדיו התגובה נושאת רק `links.self`, `links.first`, `links.prev` ו-`links.next`, ומסד הנתונים אינו מריץ ספירה. כל ערך שאינו `true` או `false` מחזיר `400`. הקישורים בתגובה שומרים על הפרמטר.
- `aggregate` — פונקציות אגרגציה מופרדות בפסיק להרצה במקום שליפת שורות: `count`, `sum`, `avg`, `stddev`, `variance`, `min`, `max`. השתמשו ב-`?aggregate=count,sum` לבקשת תת-קבוצה. תגובות אגרגציה מחזירות `data: null` עם תוצאות ב-`meta.aggregate`.
- `groupBy` — שמות עמודות מופרדים בפסיק; משמש עם `?aggregate=` לקיבוץ תוצאות. רק עמודות ב-Enum `DistinctOnColumn` של הטבלה תקפות; השרת מחזיר `400` עבור כל עמודה שהתפקיד אינו יכול לראות.
- `includeNodes` — `true` לכלול עמודות סקלריות של טבלת הבסיס (וסקלרים של ממדים מצורפים (Joined) הנקובים ב-`include=`) בתוך מערך `nodes` של כל שורת קבוצה. נדרש כאשר שאילתת קיבוץ NL מבקשת גם פרטי ממד.

- `include` — שמות קשרים מופרדים בפסיקים, באיות הפיזי, למשל `?include=order_items,shipment`: כל משאב קשור מוחזר פעם אחת ב-`included`, וכל משאב ראשי מקשר את מה שהוא כולל תחת `relationships.<name>.data` (רשימת מזהי משאבים לקשר אחד-לרבים, מזהה אחד או `null` לקשר אחד-לאחד).

התשובות הן אובייקטי משאב עם `type`/`id`/`attributes`. אף טבלה אינה נדחית בגלל שאינה מצהירה על מפתח ראשי. ה-`id` של משאב נבחר בסדר הזה:

1. המפתח הראשי המוצהר שלו. במפתח מורכב, הערכים מחוברים ב-`:` בסדר המפתח (`7:2` עבור שורה 2 של הזמנה 7). `:` או `\` בתוך ערך מוברחים עם `\`.
2. העמודה שקשר מאושר מצביע עליה.
3. עמודה בשם `id`.
4. מיקום המשאב בתגובה.

חיפוש משאב יחיד (`GET /data/jsonapi/{domain_id}/{table_name}/{id}`) מוצע רק כשה-id הוא מזהה אמיתי, אחד משלושת הראשונים. טבלה שמזוהה רק לפי מיקום עונה לבקשות רשימה ול-include אך לא לחיפושי משאב יחיד.

עבור `include`, משאב שמגיעים אליו דרך קשר many-to-one מזוהה בעמודה שהקשר מצביע עליה. משאב שמגיעים אליו דרך קשר one-to-many מזוהה במפתח הראשי שלו כשהוא מוצהר, ואחרת במיקום שלו בין המשאבים הכלולים של ההורה שלו. כל שורת בן נשארת משאב בפני עצמו.

השגיאות עוקבות אחר מבנה אובייקט השגיאה של JSON:API.

**מטמון תשובות:** הצטרפו עם כותרת בקשה, `Cache-Control: max-age=N` או `x-provisa-cache: true` (ראו [כותרות בקשה של מטמון התשובות](#response-cache-request-headers)). כל תשובה נושאת `X-Provisa-Cache: HIT|MISS`, ו-`X-Provisa-Cache-Age` בפגיעה. שתי צורות שסותרות זו את זו מחזירות `400` כאובייקט שגיאה של JSON:API.

#### פקודות JSON:API {: #jsonapi-commands }

פקודות שהוקצו לתפקיד מוגשות ב-`/data/jsonapi/<domain>/commands/<name>`.

- פקודה מסוג query: `GET /data/jsonapi/<domain>/commands/<name>` עם אותם `filter`, `sort`, `page[number]`, `page[size]` ופרמטרי הארגומנטים המוצהרים שקריאות טבלה מקבלות. השורות מוחזרות תחת `meta.rows`; שורת פקודה אינה משאב, ולכן אין מעטפת `data`.
- פקודה מסוג mutation: `POST /data/jsonapi/<domain>/commands/<name>`. הגוף הוא אובייקט JSON ששדה `meta` שלו מחזיק את הארגומנטים של הפקודה. התשובה נושאת את ערך ההחזרה תחת `meta`.

השם `commands` שמור: טבלה בשם `commands` נדחית ברישום, כך שנתיב הפקודה לעולם אינו מסתיר טבלה.

#### חוקר JSON:API {: #jsonapi-explorer }

עמוד חוקר ה-JSON:API (`/app/jsonapi`) הוא UI דפדפן מעל נקודות קצה אלה. בחרו טבלה מהרשימה המקובצת-לפי-תחום, ואז הגדירו:

- **שדות** — בחרו אילו עמודות לכלול (Sparse Fieldset); השאירו הכל לא מסומן לבקשת כל עמודה
- **קשרים** — בחרו שמות קשרים נגזרי-FK לצירוף (Sideload) דרך `?include=`
- **סינון** — שדה, אופרטור (`eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `like`), וערך
- **מיון** — שדה אחד, עולה או יורד
- **אגרגציה** — בחרו עמודות קיבוץ מהרשימה המאומתת בשרת, ואז סמנו פונקציית אגרגציה אחת או יותר; כאשר עמודות קיבוץ נבחרות, תיבת סימון "כלול Nodes" מוסיפה עמודות סקלריות של טבלת הבסיס לכל שורה
- **גודל עמוד** — משאבים לעמוד, עם ניווט ראשון/קודם/הבא/אחרון

התוצאות מוצגות בתצוגת סיכום מעוצבת (כרטיסי משאב עם עוגני קשר הניתנים ללחיצה) או בלשונית JSON גולמית. כתובת ה-URL של הבקשה החיה מוצגת וניתנת להעתקה. בחירת טבלה וגודל עמוד נשמרים בין Sessions ב-`localStorage`.

כאשר מנווטים מקישור NL "פתח ב-JSON:API", החוקר בוחר מראש את הטבלה וזורע את בורר האגרגציה מפרמטרי השאילתה שנוצרו על-ידי NL, ואז מריץ אוטומטית את הבקשה.

---

### `POST /query/nl`

שליחת שאלה בשפה טבעית. השירות מתחיל עבודה אסינכרונית ומחזיר `202 Accepted` עם `job_id` מיידית. דורש ספק LLM מוגדר תחת סעיף התצורה `ai_models`.

**גוף הבקשה:**

```json
{"q": "How many orders were placed last month?", "role": "org_admin"}
```

`strict` קובע במה השאילתות שנוצרות רשאיות להשתמש: `"api"` (ברירת המחדל), `"sql_cypher"` או `"any_join"`. לתפקיד שאינו רשאי לעקוף קשרים מאושרים, האחרון נענה כ-`"sql_cypher"`. `GET /query/nl/mode` מפרט את הבחירות שיש לתפקיד הפעיל, כ-`{"choices": [...]}`. הערכים הישנים `true` ו-`false` עדיין פועלים, כ-`"api"` וכ-`"any_join"`.

מחזיר `{"job_id": "<id>"}`. חריגה ממגבלת קצב NL לתפקיד מחזירה `429` עם כותרת `Retry-After`.

**אחזור התוצאה:**

- `GET /query/nl/{job_id}` — סקירה (Poll). מחזיר את מסמך העבודה.
- `GET /query/nl/{job_id}/stream` — SSE. אירוע `branch` אחד לכל יעד יצירה (Generation Target) עם השלמתו, ואז אירוע `done`.

שלוש לולאות יצירה (Cypher, GraphQL, SQL) רצות במקביל, כל אחת מאומתת דרך המהדר ומחודדת בעת שגיאה. ה-Prompt מוגבל ל-Schema הנראה של התפקיד. מסמך התוצאה מפתח כל ענף (Branch) לפי יעד:

```json
{
  "job_id": "<id>",
  "state": "complete",
  "branches": {
    "cypher":  {"query": "MATCH ...", "result": {...}, "error": null, "elapsed_ms": 41, "route": "direct"},
    "graphql": {"query": "{ ... }",   "result": {...}, "error": null, "elapsed_ms": 41, "route": "direct"},
    "sql":     {"query": "SELECT ...", "result": {...}, "error": null, "elapsed_ms": 41, "route": "direct"}
  }
}
```

`elapsed_ms` הוא משך הריצה של השאילתה, ו-`route` הוא איך היא נענתה: `direct` (על ידי המקור שלה), `engine` (על ידי מנוע הפדרציה) או `cache`. שניהם `null` בענף בלי שאילתה; `route` הוא גם `null` בקריאת שורה של JSON:API או OpenAPI, שנקודת הקצה שלה עונה עליה.

ענף שמיצה את האיטרציות שלו מחזיר `query: null`, `result: null` ומחרוזת `error`. כל שאילתה שנוצרת רצה תחת ההרשאות של הצרכן, עם הממשל של שלב 2; השירות לעולם לא עוקף את הממשל.

#### הדף Ask your data {: #the-ask-your-data-page }

**Ask your data** הוא [סוכן](define-an-agent.md) שמגיע עם Provisa, בדף Agents. הוא עובד בתוך התחומים ועם התפקיד שנבחרו בתיבת השאלה. Enter שואל, ו-Shift+Enter מוסיף שורה. התשובה נפתחת בסיכום ובשורות, שמצוירות כתרשים כשהוא מתאים וכטבלה בשאר המקרים. לצידן הדף אומר איך השאלה נענתה, ומתחתיהן הוא מציג את השאילתה בכל שפה. אפשר לשאול שאלת המשך בתחתית הדף.

#### Group-By ב-NL עם פרטי ממד {: #nl-group-by-with-dimension-details }

קחו שאילתת NL עם קיבוץ שמקרינה גם עמודות מטבלת ממד מצורפת, למשל "מספר הפניות לפי משתמש עם שם משתמש ודוא"ל". המריץ גוזר נתיבי נקודה לכל שדה (`dim_paths`) מעמודות הממד שב-SELECT. הנתיבים האלה ממלאים את הפרמטר `includeNodes=` בכתובות שנוצרות עבור הלוחות JSON:API ו-OpenAPI, כך שהלוחות האלה מבקשים את אותם שדות ממד מצורף שהענפים SQL ו-GraphQL פתרו. בלעדיהם, `includeNodes=true` היה מחזיר רק את השדות הסקלריים של טבלת הצבירה הבסיסית.

בחלונית ה-gRPC, `{Type}GroupByRequest` שנוצר נושא `include_nodes` (Bool) ו-`include` (מחרוזת חוזרת של שמות שדות קשר). `{Type}GroupByRow` המוחזר כולל שדה `nodes` מוקלד עם שורות פרטי הממד.

---

### `GET /data/sdl`

מחזיר את ה-GraphQL SDL עבור Schema של תפקיד.

**כותרות:** `X-Provisa-Role: <role_id>` (נדרש)

**פרמטרי שאילתה:**

- `domain` — מזהי תחום מופרדים בפסיק. כאשר מוגדר, התגובה מסוננת לתחום(ים) הנקוב(ים) והטבלאות הניתנות להגעה מהם.

**תגובה:** `text/plain` GraphQL SDL.

---

### `GET /data/introspection`

מחזיר JSON של Introspection של GraphQL, אופציונלית מסונן לפי תחום.

**כותרות:** `X-Provisa-Role: <role_id>` (נדרש)

**פרמטרי שאילתה:** `domain` — מזהי תחום מופרדים בפסיק.

**תגובה:** תוצאת Introspection מסוג `application/json`.

---

### `GET /data/graph-schema`

מחזיר את תצוגת הגרף של Schema התפקיד: תוויות Node וסוגי הקשרים שלהן, עבור לקוחות Cypher/גרף. כולל `pk_columns` לכל תווית Node כדי שהקוראים יוכלו לקבוע עמודות מפתח ראשי.

**תגובה:** `application/json` עם `node_labels` (כל אחת נושאת `pk`/`pk_columns`) ו-`relationship_types`.

כל סוג קשר נושא גם את `junction_table_name` ו-`properties`. בקשת דרך טבלת קישור, הראשון מציין את הטבלה המקשרת שהיא עוברת בה, והשני מפרט את העמודות שלה, שאפשר לקרוא כ-`r.attr` ולסנן ב-`WHERE`. בקשת שמבוססת על מפתח זר, השם הוא `null` והרשימה ריקה, וכך לקוח מבחין ביניהן. טבלת הקישור עצמה לעולם לא תווית צומת. היא הקשת, ולכן אין לה תגית בלקוח גרפים ואין לה שורה ב-`node_labels`.

---

### `GET /data/domains`

מחזיר מזהי תחום נגישים לתפקיד המבקש.

**כותרות:** `X-Provisa-Role: <role_id>` (נדרש)

**תגובה:** `["sales", "support", ...]`

---

### `GET /data/schema-version`

מחזיר את מחרוזת גרסת ה-Schema הנוכחית. משלב Nonce לכל אתחול עם מונה בנייה מחדש. לקוחות משתמשים בכך לביטול תוקף מטמוני Schema לאחר הפעלה מחדש של השרת.

**תגובה:** `{"version": "<boot-id>-<counter>"}`

---

### `GET /data/catalog`

מחזיר את הקטלוג של התפקיד שבו הבקשה רצה: הטבלאות שמוגשות לתפקיד הזה, כפי שרשימת Arrow Flight נותנת אותן.

**תגובה:** `{"tables": [{"path": ["<domain>", "<table>"], "schema": "<base64>"}]}`. `schema` היא סכמת ה-Arrow של הטבלה בקידוד Arrow IPC: כל עמודה תחת השם ש-SQL קורא אותה בו, עם הסוג הרשום, התיאור ומטא-דאטת המפתחות שלה (`primary_key`, `references`) במטא-דאטה של השדה. פקודות ומדדים אינם מפורטים.

התפקיד הוא זה ששכבת האימות קבעה (`X-Provisa-Role` יכול לבקש תפקיד מוחזק או קבוצה מופרדת בפסיקים). פריסה בלי ספק אימות מפרטת את הקטלוג כולו, כמו רשימת ה-Flight. דרייבר ה-JDBC קורא את הנתיב הזה כשפורט ה-Flight אינו נגיש.

---

### `GET /data/proto/{role_id}`

מחזיר את קובץ `.proto` שנוצר אוטומטית עבור תפקיד.

**תגובה:** Schema פרוטובאף מסוג `text/plain`.

`{role_id}` הוא תפקיד שהקורא מחזיק בו, או קבוצה מופרדת בפסיקים של תפקידים מוחזקים (`analyst,org_admin`), המוגשת כמטא-תפקיד של הקבוצה: איחוד ההרשאות של חבריה. תפקיד שהקורא אינו מחזיק בו נדחה עם `403 auth.role_not_assigned`, ומזהה מטא-תפקיד שצוין ישירות נדחה עם `403 auth.meta_role_named`. `?domains=a,b` מצמצם את ה-proto לתחומים אלה; תחום שהתפקיד אינו מגיע אליו נדחה עם `403 data.domain_not_accessible`. תפקיד ללא משטח נתונים מחזיר `404 data.no_proto_for_role`, תפקיד לא מוכר `404 data.no_role`, ומודל שטרם נבנה `503 data.schema_cache_not_ready`.

כל טבלה בסכמת התפקיד מייצרת `message` של proto. קשרים מייצרים שדות הודעה מקוננים. השירות מפרט קריאות RPC רק לטבלאות שבשורש הסכמה של התפקיד, אותן טבלאות שבטיפוס `Query` של GraphQL שלו; לטבלה מקושרת יש הודעה משלה והיא נגישה דרך הקשר שלה.

הוסיפו `?domains=a,b` כדי להגביל את הקובץ לדומיינים האלה. השירות מפרט אז קריאות RPC לטבלאות של הדומיינים שנבחרו עצמם; טבלאות המקושרות אליהן מופיעות כהודעות.

הקובץ עוקב אחר המודל. הוא נבנה מחדש יחד עם הסכמה של התפקיד בכל שינוי במודל או בתפקיד, גם עבור מטא-תפקיד. מיפוי סוגים: `integer → int32`, `bigint → int64`, `varchar → string`, `decimal → double`, `boolean → bool`, `timestamp → google.protobuf.Timestamp`.

---

### `GET /data/subscribe/{table}`

זרם Server-Sent Events עבור התראות שינוי בזמן אמת מטבלה.

מסירת ההתראות משתמשת בספק ניתן-להתקנה (Pluggable) הנבחר לפי סוג מקור: מקורות PostgreSQL משתמשים ב-`LISTEN/NOTIFY` (דרך asyncpg), מקורות MongoDB משתמשים ב-Change Streams (`collection.watch()`), ומקורות Kafka משתמשים בקבוצות צרכנים (Consumer Groups). כל ספק מיישם ממשק Watch אסינכרוני משותף. סינון RLS ואימות Schema חלים ללא תלות בספק. מקורות WebSocket ו-RSS נתמכים גם הם.

**כותרת — `X-Provisa-Sink`:** הגדירו ליעד Kafka (למשל `kafka://broker:9092/topic`) כדי להפנות אירועי שינוי ל-Sink של Kafka במקום לתגובת SSE. השרת מפעיל צרכן Sink ומחזיר `202 Accepted` במקום זרם פתוח.

### `POST /data/sources/{source_id}/signal`

מודיע ל-Provisa שמקור השתנה, בלי שורות: המקבל של אות השינוי `signal`. כל טבלה של המקור שאות השינוי שלה הוא `signal` (משלה, או, כשאין לה, של המקור) נחשבת כנכתבה, כמו בכתיבה דרך Provisa: התגובות השמורות שלה במטמון מושלכות, התצוגות הממומשות מעליה מתיישנות, ונבקשת בניית העותק שלה. בנייה של טבלה מוגנת מעומס ממתינה לחלון שמחוץ לשיא שלה. `?table=schema.table` מאותת טבלה אחת.

התפקיד של הקורא צריך זכות כתיבה, והוא חייב להגיע לתחום של כל טבלה שהוא מאותת. התגובה היא `202 Accepted` עם הטבלאות שאותתו:

```json
{"signalled": ["public.orders"]}
```

מקור שאינו קיים, או `table` שאין לו, עונים `404`; מקור בלי טבלאות על אות השינוי `signal` עונה `409`, כי לא היה מה לרענן.

---

## נקודות קצה REST לניהול (Admin) {: #admin-rest-endpoints }

### תצורה (Config) {: #config }

#### `GET /admin/config`

הורדת ה-`provisa.yaml` הנוכחי כ-`application/x-yaml` עם כותרת `Content-Disposition: attachment`.

#### `PUT /admin/config`

מעלה YAML קונפיגורציה מתוקן. השרת כותב גיבוי `.bak`, שומר את הקובץ החדש, טוען ממנו מחדש את הגדרות הפריסה, ומחיל אותו על מאגר המודל כאכלוס חד-פעמי מפורש: מה שהקובץ מצהיר מתווסף או מתעדכן דרך מאגר המודל, ודבר אינו מוסר. אתחול מאוחר יותר קורא את הגדרות הקובץ ולעולם אינו מחיל שוב את המודל שלו; אחרי ההפעלה הראשונה רק מאגר המודל הוא בעל המודל.

**גוף הבקשה:** תוכן YAML גולמי.

**תגובה:**

```json
{
  "success": true,
  "message": "Config uploaded and applied",
  "text_proposals": [
    {
      "source_id": "pg",
      "schema_name": "public",
      "table_name": "tickets",
      "proposal": {
        "status": "sampled",
        "error": null,
        "columns": [
          {"name": "notes", "prose": true, "ticked": true, "reason": "prose",
           "values": 100, "words": 12.0, "different": 0.97, "found": null}
        ],
        "key": ["id"],
        "suggested_key": null,
        "updates_followed": false,
        "suggested_timestamp": null
      }
    }
  ]
}
```

`text_proposals` מתואר תחת [הצעות טקסט של החלה](#text-proposals-of-an-apply).

בכשל טעינה מחדש: `{"success": false, "message": "<error>"}`.

#### הצעות טקסט של החלה {: #text-proposals-of-an-apply }

`PUT /admin/config` ו-`POST /admin/import/hasura/apply` מחזירים `text_proposals`: רשומה אחת לכל טבלה שההחלה רשמה לראשונה, בסדר שבו התצורה מצהירה עליהן. טבלה שכבר הייתה לארגון לא מקבלת רשומה, ולכן החלה חוזרת של אותו קובץ מחזירה רשימה ריקה. הרצת ניסיון לא רושמת דבר ולא מחזירה אף אחת.

כל רשומה נוקבת בטבלה (`source_id`, `schema_name`, `table_name`) ומחזיקה את ה-`proposal` שטופס הרישום מציג עבורה, שנקרא ממדגם של עמודות הטקסט של הטבלה:

| שדה | משמעות |
|---|---|
| `status` | `sampled`; `failed` (הטבלה רשומה, לא היה אפשר לקרוא את המדגם, `error` אומר למה); `not_read` (שום דבר לא דוגם את המקור, או שהטבלה הוצאה משימוש); `source_declares` (מקור יישומי, שהמחבר שלו מתייג את עמודות השפה הטבעית שלו בעצמו) |
| `columns` | אחת לכל עמודת טקסט שנבחנה: `ticked` הוא מה שהטופס היה מסמן כ-`natural_language`, `reason` הוא הסיבה, עם `values`, `words` (חציון המילים) ו-`different` (חלק הערכים השונים) |
| `key` | המפתח הראשי של הטבלה. ריק: שום דבר לא מסומן, ו-`suggested_key` היא העמודה שהמדגם מציע |
| `updates_followed` | האם המקור מוסר את השינויים שלו בעצמו; כשלא, `suggested_timestamp` היא העמודה שהמדגם מציע כמועד השינוי האחרון של השורה |

הצעה לא מתייגת דבר. ה-`tag_assignments` של התצורה קובעים מה מתויג.

המדגמים של החלה אחת נקראים יחד, לכל היותר 8 טבלאות בכל פעם, ולכן התשובה מחכה למדגמים האיטיים ביותר ולא לכל מדגם בתורו. מדגם שנכשל מוחזר לצד האחרים וההחלה נשארת בתוקף.

`provisa apply` מדפיס שורה לכל הצעה אחרי הספירות; `--json` מדפיס את התשובה כמות שהיא.

#### `GET /admin/config/live`

מוריד את המודל כפי שהוא, כתוב כקובץ תצורה. הקובץ מכיל את ההגדרות של קובץ הפריסה, כשכל מקטע של המודל נקרא ממאגר המודל: מאגרים, אזורים, מקורות, תחומים, תפקידים, מוצרי נתונים, מונחי מילון, טבלאות והעמודות שלהן, קשרים, מדדים, תגיות וההקצאות שלהן, מסנני שורות, commands, webhooks, טריגרים מתוזמנים וכללי שמות. כשמחילים אותו על מאגר מודל ריק, הקובץ בונה את אותו מודל. מה שהפריסה זורעת בכל מאגר (המקורות המובנים והטבלאות שלהם, תחומי המערכת, `org_admin` ו-`platform_admin`) נשאר בחוץ.

**פרמטר שאילתה:** `sections` (אופציונלי) — רשימה מופרדת בפסיקים של חלקי מודל, למשל `sources,tables`. רק החלקים האלה נכתבים; שם לא ידוע עונה 400 `settings.export_unknown_section`.

נקודת הקצה פתוחה בכל פריסה לקורא עם הזכות להגדרות הפריסה; אזור קובץ הקונפיגורציה בעמוד הניהול מציע אותה כ**ייצוא מודל**.

מחזיר `application/x-yaml` עם `Content-Disposition: attachment; filename=provisa.live.yaml`.

#### `GET /admin/config/diff`

מחזיר את שני הצדדים של השוואת התצורה, `original` (קו הבסיס בעת ההפעלה) ו-`current` (המצב החי), מנורמלים באותו אופן, כך שההשוואה מציגה רק שינויים אמיתיים ומתעלמת משינויי סדר והערות.

**תגובה:**

```json
{"original": "<yaml>", "current": "<yaml>"}
```

#### `POST /admin/config/patch`

יצירת Patch מסוג Unified-Diff מקו הבסיס לתצורה שנשלחה.

שלחו את ה-YAML המעודכן כגוף הבקשה. התשובה היא קובץ `text/x-patch` (`provisa.config.patch`) ש-`git apply` או `patch` יכולים להחיל כמו שהוא, וזה שימושי כדי להכניס שינויי תצורה שנעשו בממשק דרך צינור CI/CD.

---

### הגדרות (Settings) {: #settings }

#### `GET /admin/settings`

מחזיר את הגדרות הפלטפורמה הנוכחיות כ-JSON.

**תגובה:**

```json
{
  "redirect": {
    "enabled": true,
    "threshold": 10000,
    "default_format": "application/vnd.apache.parquet",
    "ttl": 3600
  },
  "sampling": {
    "default_sample_size": 1000
  },
  "cache": {
    "default_ttl": 300
  },
  "naming": {
    "domain_prefix": false,
    "convention": "apollo_graphql"
  },
  "relationships": {
    "auto_track_fk": true
  },
  "otel": {
    "endpoint": "http://otel-collector:4318",
    "service_name": "provisa",
    "sample_rate": 1.0,
    "support_endpoint": "",
    "support_redact_sql_literals": true,
    "support_redact_attributes": []
  }
}
```

#### `PUT /admin/settings`

מעדכן הגדרות פלטפורמה בזמן ריצה. כל שדה הוא אופציונלי, ורק מפתחות שמופיעים בגוף משתנים.

**גוף הבקשה (דוגמה חלקית):**

```json
{
  "otel": {
    "support_endpoint": "https://telemetry.vendor.com/v1/traces",
    "support_redact_sql_literals": true,
    "support_redact_attributes": ["db.statement", "user.email"]
  },
  "cache": {"default_ttl": 600}
}
```

שדות ניתנים לעדכון לפי סעיף:

- `redirect`: `enabled`, `threshold`, `default_format`, `ttl`
- `sampling`: `default_sample_size`
- `cache`: `default_ttl`
- `naming`: `domain_prefix`, `convention` — כותב לקובץ תצורה ומפעיל טעינה מחדש של Schema
- `relationships`: `auto_track_fk` — שולט רק במעקב מפתח זר (FK). קשר המבוסס על טבלת חיבור (Junction) מוצהר בעת רישום הטבלה ולעולם אינו מוסק, כך שהגדרה זו אינה מגיעה אליו.
- `otel`: `endpoint`, `service_name`, `sample_rate`, `support_endpoint`, `support_redact_sql_literals`, `support_redact_attributes`

**תגובה:**

```json
{"success": true, "updated": ["otel.support_endpoint", "cache.default_ttl"]}
```

---

### מודלי AI {: #ai-models }

#### `GET /admin/ai-models`

מחזיר את שיוכי מודל ה-AI של הארגון הפועל, רישום מודלי הווקטור, ומגבלת קצב NL.

**תגובה:**

```json
{
  "ai_models": {
    "relationship_inference": {"vendor": "anthropic", "model": "claude-sonnet-4-5"},
    "sql_generation": "...",
    "...": "..."
  },
  "model_limits": {"anthropic": {"claude-sonnet-4-5": {...}}},
  "vector_models": [...],
  "ai_endpoints": [...],
  "nl": {"rate_limit": 20},
  "api_keys_set": {"anthropic": true, "openai": false, "jev": false},
  "deployment_keys": true,
  "restart_required_note": "AI model settings apply to this org and take effect on the next query."
}
```

ל-`ai_models` יש רשומה אחת לכל תפקיד: `table_description`, `column_description`, `relationship_inference`, `sql_generation`, `table_selection`, `mcp_chat` ו-`glossary_term_finding`. כל רשומה היא שם מודל, או אובייקט עם `vendor`, `model` ו-`fallback` אופציונלי. מזהה המודל בדוגמה הוא להמחשה.

מפתחות API לעולם לא נשלחים בחזרה. `api_keys_set` רק אומר אם הארגון שמר מפתח לכל ספק ול-Jev. מפתח שסביבת הפריסה מספקת אינו נספר. `deployment_keys` הוא `true` בהתקנה של ארגון אחד, שבה ספק בלי מפתח שמור חוזר למשתנה הסביבה של הפריסה. בשרת של ארגונים רבים הוא `false`. ראו [מאיפה מגיע מפתח AI](secrets.md#where-an-ai-key-comes-from). שינויים חלים מהבקשה הבאה, בלי הפעלה מחדש.

#### `PUT /admin/ai-models`

עדכון שיוכי מודל ה-AI של הארגון, רישום מודלי הווקטור, או מגבלת קצב NL. נכנס לתוקף בבקשה הבאה.

כל רשומה ב-`vector_models` יכולה לקבוע כיצד מבקשים embeddings מהשירות שלה:

| שדה | משמעות | ברירת מחדל |
|---|---|---|
| `batch_texts` | המספר המרבי של טקסטים בבקשה אחת | `null`, המגבלה של הספק עצמו |
| `batch_tokens` | המספר המרבי של טוקנים בבקשה אחת | `null`, המגבלה של הספק עצמו |
| `concurrent_requests` | כמה בקשות רצות בו-זמנית | `4` |
| `price_per_million_tokens` | כמה השירות גובה, בדולרים לכל מיליון אסימוני קלט. טופס הרישום מתמחר בו את הריצה הראשונה של ההטמעות של טבלה | `null`, בלי הצגת מחיר או עלות |

ערך אצווה או בקשה שאינו מספר שלם גדול מאפס נדחה עם `400`, וכך גם מחיר מתחת לאפס או כזה שאינו מספר.

#### `GET /admin/ai-models/vendors/{vendor}/models`

מחזיר את שמות המודלים שספק מציע כרגע, עבור בורר המודלים.

הרשימה נקראת בזמן אמת מ-API רשימת המודלים של הספק עצמו, עם אותו מפתח שהקריאות של הארגון לאותו ספק משתמשות בו ([מאיפה מגיע מפתח AI](secrets.md#where-an-ai-key-comes-from)). מודל ששוחרר אחרי הבנייה הזו ניתן לבחירה באותו יום שהספק מתחיל להגיש אותו.

`{vendor}` יכול להיות גם המזהה של אחת מנקודות הקצה המופעלות של ה-AI שלכם. המודלים שלה נקראים אז מהכתובת של נקודת הקצה עצמה, עם המפתח של נקודת הקצה.

| סטטוס | קוד | מתי |
|---|---|---|
| `400` | `ai_models.vendor_has_no_model_api` | הספק אינו מפרסם API רשימת-מודלים ואין נקודת קצה מופעלת עם המזהה הזה. הזינו את שם המודל ישירות |
| `409` | `ai.key_required` | אין מפתח לשימוש עבור הספק |
| `409` | `ai.endpoint_key_unset` | המפתח של נקודת הקצה נפתר לכלום |
| `409` | `ai.endpoint_key_from_server`, `ai.endpoint_address_from_server` | בשרת של ארגונים רבים, המפתח או הכתובת של נקודת הקצה מגיעים מסביבת השרת |
| `502` | `ai_models.vendor_list_failed` | הספק דחה את הרשימה עם שגיאת HTTP |
| `502` | `ai_models.vendor_unreachable` | לא ניתן היה להגיע לספק |

---

### מנוע פדרציה {: #federation-engine }

#### `GET /admin/federation-engine`

מחזיר את בחירת מנוע הפדרציה הנוכחית, תצורת החיבור שלה, ואת מרשם המנועים הבחירים המלא.

**תגובה:**

```json
{
  "current": "trino",
  "persisted": "trino",
  "registry": [
    {"key": "trino", "label": "Trino (embedded)", "fields": [...]},
    {"key": "duckdb", "label": "DuckDB", "fields": []}
  ],
  "note": "Changing the federation engine takes effect after the service is restarted."
}
```

המפתח `current` הוא המנוע הפועל כרגע; `persisted` הוא מה שנכתב לקובץ התצורה ויטען באתחול הבא. הם מתפצלים כאשר התצורה שונתה אך השירות טרם הופעל מחדש.

#### `PUT /admin/federation-engine`

שמירה קבועה של בחירת מנוע פדרציה.

**גוף הבקשה:**

```json
{"engine": "trino", "federation_engine_url": "http://trino-coordinator:8080"}
```

הבחירה נכתבת לתצורת הפלטפורמה ונכנסת לתוקף אחרי ההפעלה מחדש הבאה של השירות, כי המנוע נבחר פעם אחת בעת האתחול.

---

### מדיניות תחום (Domain Policy) {: #domain-policy }

#### `POST /admin/domain-policy`

שינוי מדיניות התחום של הארגון הפועל (`use_domains` / `default_domain`).

ההחלפה אינה מוחקת דבר. היא נדחית עם `409` והקוד `settings.domain_policy_catalog_exists` כל עוד לארגון הפעיל יש קטלוג: טבלה, מקור או תחום רשומים שהפריסה לא הוסיפה בעצמה. ה-`params` של הדחייה סופרים כל סוג (`tables`, `sources`, `domains`). הסירו קודם את האובייקטים האלה, כל אחד בפעולה שלו, ואז החליפו. כשקובץ הקונפיגורציה מצהיר על חלק מהקטלוג הזה, הקוד הוא `settings.domain_policy_catalog_in_config`: הטעינה הבאה הייתה משחזרת אותו, ולכן המדיניות נקבעת בקובץ הקונפיגורציה.

**גוף הבקשה:**

```json
{
  "use_domains": true,
  "default_domain": "default"
}
```

`use_domains: null` מנקה את דריסת (Override) הארגון וחוזר להגדרת רמת הפריסה. `use_domains: false` דורש `default_domain` (שם התחום היחיד שכל הטבלאות נוחתות בו). בניית הקטלוג מחדש היא סינכרונית; התגובה מוחזרת ברגע שה-Schema-ים מוכנים.

---

### תצפיתיות (Observability) {: #observability }

#### `GET /admin/traces/recent`

מחזיר עד N Spans שהושלמו לאחרונה ממאגר ה-Span בזיכרון.

**פרמטרי שאילתה:** `limit` (ברירת מחדל 50, מקסימום 200)

**תגובה:** `{"traces": [...]}`

#### `GET /admin/dashboard/usage`

נתוני השאילתות שמאחורי [לוח הניהול](admin.md#admin-dashboard), עבור הארגון שלכם. `period` הוא `24h`, `7d` או `30d`. נדרשת הזכות `observability`, והתשובה היא `409` כשיומן השאילתות כבוי.

#### `POST /admin/query-engine/reload-catalog`

טעינה מחדש חמה (Hot-Reload) של קטלוג בעל שם במתאם מנוע הפדרציה דרך ה-API של REST שלו. מחבר מחדש את החיבור הפנימי של Provisa ומריץ מחדש OTel DDL.

**פרמטרי שאילתה:** `catalog` (ברירת מחדל `"otel"`)

**תגובה:**

```json
{"success": true, "errors": []}
```

#### `POST /admin/query-engine/restart`

הפעלה מחדש של מיכל (Container) מנוע הפדרציה (Single-Node dev בלבד).

**פרמטרי שאילתה:** `container` (ברירת מחדל למשתנה סביבה `QUERY_ENGINE_CONTAINER`, ואז `"trino"`)

---

### גילוי (Discovery) {: #discovery }

#### `POST /admin/discover/relationships`

הרצת גילוי קשרים בזמן שאתם ממתינים. הריצה נשמרת כמו אחת שהתחילה מדיאלוג הגילוי, וההצעות שלה נשמרות כמועמדים.

**גוף הבקשה:**

```json
{
  "scope": "domain",
  "domain_id": "sales",
  "kinds": ["foreign_keys", "semantics"]
}
```

`scope` הוא אחד מ-`"table"`, `"domain"` או `"cross-domain"`. Scope מסוג `"table"` משווה את הטבלאות של הדומיין של אותה טבלה ודורש `table_id` (מספר שלם). Scope מסוג `"domain"` דורש `domain_id`. Scope מסוג `"cross-domain"` משווה את הטבלאות של כל דומיין. כדי להשוות דומיינים או טבלאות נבחרים, התחילו ריצה עם `POST /admin/discover/runs`.

הקורא צריך את היכולת `create_relationship`.

| סטטוס | קוד | מתי |
|---|---|---|
| `400` | `discovery.table_id_required` | `scope` הוא `"table"` ו-`table_id` חסר |
| `400` | `discovery.domain_id_required` | `scope` הוא `"domain"` ו-`domain_id` חסר |
| `404` | `discovery.table_not_found` | `table_id` אינו נוקב באף טבלה רשומה |
| `422` | — | בגוף יש שדה שלא נקוב כאן, או ש-`kinds` ריק |

`kinds` נוקב לפחות באחד מ-`"foreign_keys"` ו-`"semantics"`. הסוג `semantics` שואל את המודל שהארגון שלכם הקצה להסקת קשרים. כשלספק של המודל אין מפתח לשימוש, הבקשה נדחית עם `409` והקוד `discovery.semantics_unavailable`.

**תגובה.** הריצה, מספר המועמדים שנמצאו, המזהים שלהם, ודוח לכל סוג שרץ:

```json
{"run": {...}, "candidates_found": 12, "stored_ids": [1, 2, 3], "foreign_keys": {...}, "semantics": {...}}
```

ריצה שנכשלת עונה `502` עם הקוד `discovery.run_failed`.

#### מיפויי MDM {: #mdm-mappings }

ריצה שהסתיימה יכולה גם להציע תצוגות שמתרגמות crosswalk של MDM חיצוני לזה של Provisa. [פענוח ישויות](entity-resolution.md) מסביר את הסקירה. כל נתיב צריך `create_relationship`.

| שיטה | נתיב | מה הוא עושה |
| --- | --- | --- |
| `GET` | `/admin/discover/runs/{run_id}/mdm-mappings` | הטבלאות שנראות כמו crosswalk, כל אחת עם התצוגה המוצעת, מה שהתצוגה נותנת והראיות. עונה `409` בזמן שהריצה נמשכת |
| `POST` | `/admin/discover/mdm-mappings/sql` | התצוגה לקריאות שבחרתם, כשאפשר לקרוא עמודה ביותר מדרך אחת |
| `POST` | `/admin/discover/mdm-mappings/preview` | מה ה-SQL שערכתם נותן. גוף: `entity`, `sql` |
| `POST` | `/admin/discover/mdm-mappings` | יצירת התצוגה. גוף: `name`, `domain_id`, `sql`. צריך גם `create_view` |

#### `GET /admin/discover/candidates`

רשימת מועמדי קשר ממתינים.

#### `POST /admin/discover/candidates/{candidate_id}/accept`

אישור מועמד ורישומו כקשר.

**גוף הבקשה (אופציונלי):** `{"name": "custom-relationship-name"}`

#### `POST /admin/discover/candidates/{candidate_id}/reject`

דחיית מועמד.

**גוף הבקשה:** `{"reason": "Not a real join"}`

#### `GET /admin/discover/candidates/rejected/count`

מחזיר ספירת מועמדים שנדחו.

#### `DELETE /admin/discover/candidates/rejected`

מחיקת כל המועמדים שנדחו.

---

### סריקת מקור (Source Crawl) {: #source-crawl }

#### `POST /admin/sources/crawl`

סריקת מקור נתונים כדי לבצע Introspection ל-Schema שלו ולרשום טבלאות.

---

### חיפוש טבלאות מקור {: #source-table-search }

#### `GET /admin/sources/{source_id}/tables/search`

חיפוש טבלאות זמינות (עדיין לא רשומות) במקור לפי שם.

---

### פרופיל טבלה {: #table-profiling }

#### `POST /admin/tables/{table_id}/profile`

מריץ פרופיל עמודות על טבלה רשומה: קרדינליות, מינימום/מקסימום ושיעורי null.

---

### תיאורי מקור {: #source-descriptions }

#### `POST /admin/source-meta/db-description`

יצירת תיאורים בסיוע LLM עבור טבלאות ועמודות של מקור.

---

### אחסון אובייקטים {: #object-storage }

#### `GET /admin/org-storage`

דיווח על טביעת רגל האחסון של הארגון הפועל מול מכסת הפלטפורמה שלו, והאם הארגון רשם אחסון משלו.

כאשר לארגון רשום DSN משלו, ה-Materializations שלו הולכים לשם ואינם נספרים עוד כנגד המכסה. ה-DSN עצמו לעולם אינו מוחזר.

#### `GET /admin/platform/orgs/{org_id}/storage`

אותו דוח עבור ארגון בשם. דורש מנהל פלטפורמה.

#### `PUT /admin/platform/orgs/{org_id}/storage`

רישום (או ניקוי) אחסון Materialization משלו של ארגון בשם. דורש מנהל פלטפורמה; ארגון שאינו קיים הוא 404.

**גוף הבקשה:**

```json
{"storage_url": "s3://my-bucket/provisa?region=us-east-1&access_key=..."}
```

ה-DSN נבדק מול מנוע הפדרציה לפני שהוא מתקבל, כך ש-DSN שאינו שמיש נכשל ברישום ולא שעות אחר כך בזמן רענון. הערך מוצפן במנוחה ולעולם לא מוחזר ב-GET.

שלחו `storage_url: null` כדי לנקות את האחסון העצמי של הארגון ולהחזיר את ה-Materializations שלו לאחסון הפלטפורמה (ולמכסה). זמן הריצה (Runtime) של הארגון נבנה מחדש באותה קריאה, כך שהאחסון החדש בתוקף מיידית.

---

### הצפנת ארגון {: #org-encryption }

#### `GET /admin/org-encryption`

מחזיר את מצב המפתח הנוכחי של הארגון: טביעת אצבע (Fingerprint), מזהה, ומקור. לעולם אינו מחזיר חומר מפתח.

כאשר לארגון לא הוגדר מפתח, מחזיר `{"configured": false}`. כל ארגון מתחיל במצב זה ויורש את מפתח הפריסה.

#### `PUT /admin/org-encryption`

הגדרה או סבב (Rotation) של מפתח ההצפנה במנוחה של הארגון.

**גוף הבקשה:**

```json
{"key_b64": "<32 raw bytes, base64-encoded>"}
```

השמיטו את `key_b64` כדי ש-Provisa ייצר מפתח. זו הבחירה הבטוחה ביותר, כי המפתח לעולם לא מופיע בלוח העתקה או ביומן בקשות. כשמספקים `key_b64`, מביאים מפתח משלכם.

סבב מוסיף רשומה פעילה חדשה לטבעת המפתחות (Key Ring) ושומר את הישנה, כך שנתונים שנכתבו תחת המפתח הקודם נשארים קריאים. סבב אינו הצפנה מחדש. אין נקודת קצה למחיקה: פרישת המפתח האחרון הייתה הופכת כל מטען עטוף (Wrapped) לבלתי קריא.

טבעת ה-Live נקשרת מחדש באותה קריאה, כך שהכתיבה המוצפנת הבאה משתמשת במפתח החדש מיידית.

---

### ייבוא Hasura / DDN {: #hasura-ddn-import }

#### `POST /admin/import/hasura/preview`

המרת ארכיון פרויקט Hasura v2 או DDN לתצורת Provisa מוצעת ללא כתיבה.

**גוף הבקשה:**

```json
{
  "filename": "my-project.zip",
  "content_b64": "<base64-encoded archive>",
  "flavor": "auto",
  "domain_map": {"public": "sales"},
  "source_overrides": {}
}
```

`flavor` הוא `"auto"` (מזוהה ממבנה הארכיון), `"hasura_v2"`, או `"ddn"`.

**תגובה:**

```json
{
  "config_yaml": "...",
  "warnings": ["..."],
  "summary": {
    "sources": 1, "domains": 2, "tables": 40,
    "columns": 180, "roles": 3, "relationships": 15, "rls_rules": 6
  }
}
```

דבר אינו נשמר. התצוגה המקדימה אינה נשמרת במטמון בצד השרת; `apply` לוקח את ה-YAML שסיפקתם, כך שמה שמיושם הוא בדיוק מה שנבדק (ואופציונלית נערך).

#### `POST /admin/import/hasura/apply`

טעינת תצורה שנבדקה מראש לארגון הפועל.

**גוף הבקשה:**

```json
{"config_yaml": "<yaml string>"}
```

ייבוא הוא אכלוס חד-פעמי מפורש של מאגר המודל של הארגון הפעיל, אותה החלה כמו `PUT /admin/config`: הוא מוסיף ומעדכן דרך מאגר המודל את מה שהקונפיגורציה המיובאת מצהירה, עם הגנות וגרסאות, ואינו מוחק דבר שאינו מוזכר בה. אין שדה `replace`. קטלוגי המנוע של המקורות המוצהרים, המאגרים של הארגון והסכמות שלו נבנים מחדש לפני שהתגובה חוזרת.

**תשובה.** `{"summary": {...}, "text_proposals": [...]}`. `summary` מחזיק את הספירות של מה שהתצורה המיובאת מצהירה. `text_proposals` מתואר תחת [הצעות טקסט של החלה](#text-proposals-of-an-apply); דף הייבוא מפרט אותן אחרי החלה.

---

### חליפין Apache Ossie {: #apache-ossie-interchange }

#### `GET /admin/ossie`

ייצוא המודל המְמוּשְל של הארגון כמסמך YAML של Apache Ossie (incubating).

המסמך נבנה מהמצב החי בכל בקשה ולעולם לא נשמר במטמון, כך שהוא לא יכול להיות מיושן. טבלאות הופכות לאובייקטי `dataset`, עמודות לאובייקטי `field`, וקשרים ממופים לאובייקטי `relationship` של Ossie.

מחזיר `text/yaml` עם `Content-Disposition: attachment; filename=provisa.ossie.yaml`.

#### `GET /admin/dbt/sources`

מוריד את הקטלוג המנוהל כ-`sources.yml` של dbt, כפי שהוא מוגש לתפקיד אחד.

**פרמטר שאילתה:** `role` — תפקיד שהקורא מחזיק, או כל תפקיד למחזיק `access_config`.

מחזיר `text/yaml` עם `Content-Disposition: attachment; filename=provisa.sources.yml`. תפקיד לא ידוע הוא `404` עם הקוד `dbt_sources.unknown_role`. מה הקובץ מכיל, ראו [אינטגרציות](integrations.md#dbt-sources-file).

#### `POST /admin/ossie/import`

ניתוח מסמך YAML או JSON של Ossie והחזרת הצעות רישום טבלה וקשר.

**גוף הבקשה:** YAML או JSON גולמי של Ossie. הפורמט מזוהה אוטומטית.

**תגובה:**

```json
{
  "proposals": {
    "tables": [...],
    "relationships": [...]
  }
}
```

דבר אינו נרשם. השתמשו במסך הבדיקה של ה-UI המנהל כדי לאשר או לצמצם הצעות לפני שכל מוטציה מופעלת.

---

### פעולות (Functions ו-Webhooks) {: #actions-functions-and-webhooks }

כל נקודות הקצה תחת הקידומת `/admin/actions`.

כל הפעלה, בין אם מ-GraphQL, SQL, Cypher, Bolt, Arrow Flight, MCP `run_sql` או Provisa gRPC, עוברת דרך מבצע מנוהל אחד. הוא אוכף את הקצאת ה-command (`visible_to`), את הזכות `write` למוטציה ואת הממשל, בכל פעם באותו אופן. תחביר הקריאה לכל פרוטוקול נמצא ב-[docs/integrations.md](integrations.md#invoking-commands-across-protocols).

#### `GET /admin/actions`

מחזיר את כל ה-Functions וה-Webhooks של מסד הנתונים במעקב.

**תגובה:**

```json
{
  "functions": [
    {
      "name": "random_grpc_set",
      "implKind": "grpc",
      "binding": {"target": "localhost:50071", "method": "/provisa.demo.RandomData/GetRandomSet"},
      "returns": "",
      "returnSchema": {
        "type": "array",
        "items": {"type": "object", "properties": {"id": {"type": "integer"}, "region": {"type": "string"}}}
      },
      "arguments": [],
      "visibleTo": ["admin"],
      "domainId": "pet-store",
      "description": "Demo gRPC command returning random rows",
      "kind": "query"
    }
  ],
  "webhooks": [
    {
      "name": "add-pet",
      "url": "https://petstore.example.com/pets",
      "method": "POST",
      "kind": "mutation",
      "approved": true
    }
  ]
}
```

כל אובייקט Webhook נושא Boolean בשם `approved`. Webhook מאושר ברגע ש-Steward מבצע את בקשת היצירה שלו; Webhooks המוצהרים בתצורה מאושרים אוטומטית. Webhook לא מאושר רשום אך אינו חשוף בשום משטח.

#### `POST /admin/actions/functions`

רישום Function במעקב (פקודה).

**שדות מפתח:**

| שדה | נדרש | תיאור |
| --- | --- | --- |
| `name` | כן | שם פקודה ייחודי |
| `kind` | כן | `"query"` → שדה Query של GraphQL; `"mutation"` → שדה Mutation |
| `implKind` | לא | כיצד הפקודה רצה — ראו הטבלה למטה (ברירת מחדל `source_procedure`) |
| `binding` | לא | פרטי חיבור ספציפיים ל-`implKind` (אובייקט JSON) |
| `returnSchema` | לא | JSON Schema `{type:"array", items:{type:"object", properties:{...}}}` — הופך את הפקודה למחזירה-קבוצה (Set-Returning) בכל משטח |
| `arguments` | לא | הגדרות ארגומנט `[{name, type}]`; סדר מיקומי חשוב עבור קוראי SQL ו-Bolt |
| `visibleTo` | לא | מזהי תפקידים שה-command משויך אליהם (ריק: כל תפקיד). `mutation` דורשת בנוסף את הזכות `write` |
| `domainId` | לא | תחום עבור מיקום GraphQL ובקרת גישה |

**ערכי `implKind`:**

| `implKind` | מה רץ | שדות `binding` |
| --- | --- | --- |
| `source_procedure` | פרוצדורה מאוחסנת במקור רשום (ברירת מחדל) | `sourceId`, `schemaName`, `functionName` |
| `script` | סקריפט צד-שרת (קוד מארח) | `script` |
| `http` | קריאת HTTP יוצאת | `url`, `method` |
| `grpc` | קריאת gRPC יוצאת לשרת חיצוני | `target`, `method` |
| `python` | Callable של Python המתארח על-ידי Provisa (קוד מארח) | `callable` (למשל `"demo.py_functions:random_dataset"`) |

`script` ו-`python` הם קוד מארח. כל עוד הגדרת הפריסה `commands.allow_host_code` כבויה, כפי שהיא כברירת מחדל, רישום, עדכון או קריאה של פקודה כזו נדחים עם HTTP 403 והקוד `functions.host_code_refused` (ראו [קוד מארח](commands.md#host-code)).

פקודת ההדגמה `random_grpc_set` (`implKind: grpc`) מדגימה פקודה מחזירת-קבוצה עם `returnSchema`; היא נמצאת ב-`config/provisa-install.yaml`.

#### `PUT /admin/actions/functions/{name}`

עדכון Function במעקב לפי שם.

#### `DELETE /admin/actions/functions/{name}`

מחיקת Function במעקב לפי שם.

#### `POST /admin/actions/webhooks`

רושם webhook במעקב. רישום או עדכון של webhook מכניסים לתור בקשת אישור ל-Steward, וה-webhook הופך פעיל בכל המשטחים רק אחרי ש-Steward מאשר אותו. webhooks שהוצהרו בתצורה מאושרים אוטומטית. **שדות בגוף הבקשה:** `name`, `url`, `method`, `timeoutMs`, `returns`, `inlineReturnType`, `arguments`, `visibleTo`, `domainId`, `description`, `kind`.

#### `PUT /admin/actions/webhooks/{name}`

עדכון Webhook במעקב לפי שם. כל עריכה מאפסת את האישור למצב ממתין עד לאישור מחדש.

#### `DELETE /admin/actions/webhooks/{name}`

מחיקת Webhook במעקב לפי שם.

#### `POST /admin/actions/test`

בדיקת פעולה (Function או Webhook) לפי שם.

---

### סוכנים {: #agents }

ל[סוכנים](define-an-agent.md) יש שתי קבוצות של נתיבים. הראשונה מיועדת לכל מי שיש לו זכות לסוכן:

| שיטה | נתיב | מה הוא עושה |
|---|---|---|
| `GET` | `/admin/agents` | הסוכנים שאתם יכולים להשתמש בהם |
| `GET` | `/admin/agents/{name}` | אחד מהם |
| `GET` | `/admin/agents/{name}/contract` | מה קריאה מקבלת ואילו תוצאות היא מחזירה |
| `GET` | `/admin/agents/{name}/page` | פריסת הדף, וכל הגדרה עם הערך שלכם |
| `PUT` | `/admin/agents/{name}/settings` | שמירת ההגדרות שלכם. הגדרה שהושמטה חוזרת לברירת המחדל שלה |
| `POST` | `/admin/agents/{name}/widgets/{at}/rows` | השורות של הבלוק באותו מקום בדף, עבור ערכי הדף שאתם שולחים |

השנייה צריכה `agent_rw` בתחום של הסוכן:

| שיטה | נתיב | מה הוא עושה |
|---|---|---|
| `GET` | `/admin/agent-definitions` | ההגדרות המלאות בתחומים שלכם |
| `GET` | `/admin/agent-definitions/{name}` | הגדרה אחת |
| `PUT` | `/admin/agent-definitions/{name}` | יצירה או החלפה של סוכן |
| `DELETE` | `/admin/agent-definitions/{name}` | מחיקה שלו. נדחית כל עוד סוכן אחר משתמש בו |
| `POST` | `/admin/agent-definitions/{name}/page` | הדף שהגדרה הייתה מציירת, בלי לשמור אותה |
| `POST` | `/admin/agent-definitions/{name}/pin` | הוספת תשובה מהשיחה לדף |
| `POST` | `/admin/agent-definitions/{name}/plan` | הצעדים של שיחה כתוכנית קבועה, לקריאה ולשמירה |
| `GET` | `/admin/agent-widgets` | הבלוקים שדף יכול להחזיק, עם הפרמטרים שלהם |
| `GET` | `/admin/agent-models` | הספקים שצעד יכול לנקוב בהם. הוסיפו `/{provider}` כדי לקבל את המודלים שלו |

כדי לדבר עם סוכן על HTTP, ראו [פורמט הבקשות והאירועים](embedded-agents.md#the-request-and-event-format).

### תפקידים (Roles) {: #roles }

כל נקודות הקצה תחת הקידומת `/admin/roles`.

| שיטה | נתיב | תיאור |
| --- | --- | --- |
| `GET` | `/admin/roles/` | רשימת כל התפקידים |
| `POST` | `/admin/roles/` | יצירת תפקיד |
| `PUT` | `/admin/roles/{role_id}` | עדכון תפקיד |
| `DELETE` | `/admin/roles/{role_id}` | מחיקת תפקיד |

---

### משתמשים (Users) {: #users }

כל נקודות הקצה תחת הקידומת `/admin/users`.

| שיטה | נתיב | תיאור |
| --- | --- | --- |
| `POST` | `/admin/users/` | יצירת משתמש מקומי |
| `GET` | `/admin/users/` | רשימת משתמשים מקומיים |
| `GET` | `/admin/users/{user_id}` | קבלת משתמש |
| `PUT` | `/admin/users/{user_id}` | עדכון משתמש |
| `PATCH` | `/admin/users/{user_id}/password` | שינוי סיסמה |
| `DELETE` | `/admin/users/{user_id}` | מחיקת משתמש |
| `GET` | `/admin/users/{user_id}/assignments` | רשימת שיוכי תפקיד |
| `POST` | `/admin/users/{user_id}/assignments` | הוספת שיוך תפקיד |
| `DELETE` | `/admin/users/{user_id}/assignments/{assignment_id}` | הסרת שיוך תפקיד |

כל אחד יכול לשנות את הסיסמה שלו. בשאר המקרים, יצירה, שינוי או מחיקה של חשבון דורשים `user_management` ב-`prod`, לא משנה איזו סביבה משרתת את הבקשה. הקצאות תפקידים שייכות לסביבה אחת, ולכן הן דורשות אותה שם.

בפריסה עם כמה ארגונים, מנהל רואה רק את החשבונות של חברי הארגון שלו. כל חשבון אחר עונה `404`. חשבון ששייך גם לארגון אחר, או מחזיק בזכות פלטפורמה שאין למנהל, ניתן לשינוי רק על ידי אותו אדם או על ידי מנהל פלטפורמה. ניסיון עונה `403` עם הקוד `users.account_beyond_org`. המנהל עדיין יכול להסיר את אותו אדם מהארגון שלו.

---

### ארגונים (Organizations) {: #organizations }

כל נקודות הקצה תחת `/admin/orgs`.

| שיטה | נתיב | תיאור |
| --- | --- | --- |
| `GET` | `/admin/orgs/` | רשימת ארגונים |
| `POST` | `/admin/orgs/` | יצירת ארגון |
| `PUT` | `/admin/orgs/{org_id}` | עדכון ארגון |
| `DELETE` | `/admin/orgs/{org_id}` | מחיקת ארגון |
| `GET` | `/admin/orgs/{org_id}/members` | רשימת חברים |
| `POST` | `/admin/orgs/{org_id}/members` | הוספת חבר |
| `DELETE` | `/admin/orgs/{org_id}/members/{user_id}` | הסרת חבר |

חברות והזמנות דורשות `user_management` ב-`prod` של הארגון. כשבפריסה יש כמה ארגונים, מנהל ארגון יכול לנקוב רק באנשים שכבר חברים, וכל אחד אחר עונה `403` עם הקוד `orgs.member_by_invitation`. אנשים חדשים מצטרפים ב[הזמנה](#invites). מנהל פלטפורמה יכול להוסיף כל אחד.

---

### הזמנות (Invites) {: #invites }

כל נקודות הקצה תחת `/admin/invites`.

| שיטה | נתיב | תיאור |
| --- | --- | --- |
| `POST` | `/admin/invites/` | יצירת הזמנה |
| `GET` | `/admin/invites/` | רשימת הזמנות ממתינות |
| `DELETE` | `/admin/invites/{token}` | ביטול הזמנה |

---

### Admin GraphQL

#### `POST /admin/graphql`

נקודת קצה Strawberry GraphQL עבור כל פעולות הניהול: CRUD של מקורות וטבלאות, ניהול קשרים, תצורת תחום, כללי RLS, בקרת מטמון, מוסכמות שמות, ניהול משימות מתוזמנות, והידור שאילתה.

להפניה המלאה לסכמה (כל שדה Query, שדה Mutation, וטיפוס קלט/פלט) ראו [הפניית Admin GraphQL API](admin-graphql.md).

**מוטציות מפתח:**

```graphql
# Cache
mutation { update_source_cache(source_id: "sales-pg", enabled: true, ttl: 600) { success } }
mutation { update_table_cache(table_id: 1, ttl: 60) { success } }

# Naming conventions
mutation { update_source_naming(source_id: "legacy-db", convention: "camelCase") { success } }
mutation { update_table_naming(table_id: 1, convention: "PascalCase") { success } }

# Scheduled tasks
mutation { toggle_scheduled_task(name: "daily-report", enabled: false) { success } }

# Compile a query (returns enforcement metadata and routed SQL)
mutation {
  compile_query(input: {role: "admin", query: "{ orders { id } }"}) {
    sql semantic_sql trino_sql direct_sql route route_reason sources root_field
    enforcement { rls_filters_applied columns_excluded masking_applied }
  }
}
```

---

### הגדרה ראשונית (Setup) {: #setup }

#### `GET /setup/status`

מחזיר את מצב ההגדרה של ריצה ראשונה. תמיד לא מאומת.

#### `POST /setup/`

השלמת הגדרת ריצה ראשונה.

---

## בדיקת תקינות (Health Check) {: #health-check }

#### `GET /health` או `HEAD /health` {: #get-health-or-head-health }

מחזיר `{"status": "ok"}`. תמיד לא מאומת.

---

## תגובות שגיאה {: #error-responses }

| סטטוס | משמעות |
| --- | --- |
| 400 | שאילתה לא תקינה, שגיאת אימות, או שגיאת ניתוח SQL |
| 401 | אסימון אימות חסר או לא תקין |
| 403 | יכולות לא מספיקות; הפרת ממשל |
| 404 | תפקיד, משאב, או קובץ תצורה לא נמצא |
| 422 | כותרת נדרשת חסרה (למשל `X-Provisa-Role`) |
| 503 | מסד נתונים או מקור לא מחובר; תלות לא זמינה |
| 504 | הבקשה עברה Timeout |

הפרות ממשל ב-`POST /data/sql` מחזירות HTTP 403 עם גוף מובנה:

```json
{
  "detail": {
    "violations": [
      {"code": "V000", "message": "Table 'orders' is not accessible for role 'analyst'"}
    ]
  }
}
```

כל שגיאה אחרת משתמשת ב-: `{"detail": "<message>"}`.

---

## נקודת קצה Arrow Flight {: #arrow-flight-endpoint }

פורט `8815`. תעבורה עמודתית (Columnar) ילידית של Arrow מעל gRPC.

שאילתות וגילוי קטלוג שניהם זמינים על אותו חיבור. Pipeline הממשל המלא (RLS, מיסוך, Sampling) מיושם על כל שאילתה.

גילוי הקטלוג (`list_flights`, `get_flight_info`, `get_schema` וכרטיס בלי `query`) מפרט את מה שהוענק לתפקיד של הקורא. כשהאימות פעיל, שלוש הקריאות שבלי כרטיס לוקחות את האישורים מכותרת הקריאה `authorization: Bearer` ואת התפקיד מ-`x-provisa-role`, ונדחות בלי אישורים; ראו [אינטגרציות](integrations.md#arrow-flight-clients). כרטיס נושא את האישורים בעצמו, בשדה `token`.

**פורמט כרטיס (Ticket)** (JSON):

```json
{"query": "{ customers { name email } }", "role": "analyst", "variables": {}}
```

`variables` מחזיק את המשתנים של שאילתת GraphQL, או את הפרמטרים של שאילתת Cypher לפי שם ובלי ה-`$`. לגבי Cypher, ראו [ייצוא תוצאות Cypher גדולות עם Arrow Flight](cypher-over-flight.md#a-raw-flight-ticket).

**שימוש (Python):**

```python
import pyarrow.flight as flight

client = flight.FlightClient("grpc://localhost:8815")
ticket = flight.Ticket(b'{"query": "{ orders { id amount } }", "role": "admin"}')
# Stream batch-by-batch
for batch in client.do_get(ticket):
    process(batch.data)
# Or read all at once
table = client.do_get(ticket).read_all()
```

רוב התשובות מוזרמות: Provisa שולחת כל אצוות רשומות מיד כשהיא קוראת אותה. חלקן נקראות במלואן לפני שליחת האצווה הראשונה, ובהן תשובה ממטמון התשובות, תוצאה של פקודה, `SELECT` של SPARQL, שאילתת GraphQL שנענית ישירות ממקור אחד, וקריאה ממקור שהדרייבר שלו אינו יכול להזרים.

כאשר Trino הוא המנוע, תוצאות השאילתות שלו מגיעות ל-Provisa דרך ה-proxy של Zaychik Flight SQL (`ZAYCHIK_HOST` ו-`ZAYCHIK_PORT`, ברירת המחדל 8480). אין דרך אחרת. אם אי אפשר להגיע ל-proxy, Provisa מנסה שוב במשך עד `PROVISA_RETRY_BUDGET_SECS` (30 שניות כברירת מחדל), ואז הבקשה נכשלת עם שגיאת החיבור.

**אזהרות.** מה שתגובה מדווחת על עצמה עובר בזרם כ-`app_metadata` של אצווה בלי שורות: `{"provisa_warnings": [{"code", "params", "message"}]}`. אזהרות שידועות לפני קריאת השורות מגיעות באצווה בלי שורות לפניהן. אזהרה שידועה רק אחרי קריאת השורות מגיעה באצווה שנייה בלי שורות, האחרונה בזרם: `statement.rows_cut` אומרת שהתגובה נקטעה במגבלת השורות ושורות נוספות תואמות. קראו את `app_metadata` בכל אצווה, כולל האחרונה.

---

## נקודת קצה Protobuf gRPC {: #protobuf-grpc-endpoint }

פורט `50051` (עקיפה עם משתנה סביבה `GRPC_PORT` או תצורת `server.grpc_port`).

העבירו את התפקיד במפתח המטא-דאטה של gRPC `x-provisa-role`. אם חסר, השרת מבטל (Aborts) עם `UNAUTHENTICATED`.

הורידו את ה-Proto הספציפי-תפקיד מ-`GET /data/proto/{role_id}`. רק טבלאות ועמודות הנראות לאותו תפקיד מופיעות.

```proto
service ProvisaService {
  rpc QueryOrders (QueryOrdersRequest) returns (stream Orders);
  rpc InsertOrders (InsertOrdersRequest) returns (InsertOrdersResponse);
}
```

כל טבלה בשורש הסכמה של התפקיד מייצרת RPC זורם `Query{TypeName}`. אלה הטבלאות שהטיפוס `Query` של GraphQL של התפקיד מפרט. לטבלה שהתפקיד מגיע אליה רק דרך קשר אין RPC משלה, כשם שאין לה שדה שורש ב-GraphQL. קריאות `Insert{TypeName}` קיימות לשם סימטריית הסכמה אך נכשלות עם `UNIMPLEMENTED`.

**פרמטרים.** לטבלה עם פרמטרים (טבלה שנרשמה מעל API, או טבלת שאילתה) יש הודעה `{TypeName}Params`, שדה אופציונלי לכל פרמטר, בשמו ללא הקידומת `_nf_`, ו-`Query{TypeName}Request` נושא אותה כ-`params`. כל ערך שנקבע שם מגיע למקור כפרמטר, כשהוא קשור בהוראה; שם שאינו פרמטר של הטבלה נדחה עם `INVALID_ARGUMENT`, וקריאה שחסר בה פרמטר חובה נדחית ומציינת את שמו. ה-proxy של gRPC מעל HTTP מקבל את אותם ערכים באובייקט `params` של הגוף (HTTP 400, קוד `data.invalid_parameter`, לשם לא מוכר או לערך מסוג JSON שגוי).

**תנאים, סדר וארגומנטים של שדות.** `Query{TypeName}Request` מקבל `filter` לשוויון על עמודות ו-`where` לתנאי שלם: `google.protobuf.Struct` במבנה של הארגומנט `where` ב-GraphQL, עם שמות השדות של ההודעה. `order_by` הוא רשימה של `{field, direction}`; `field` יכול להיות נתיב נקודות דרך קשר ליחיד. `field_args` הוא `Struct` שמכיל את הארגומנטים של השדות הנקראים, לפי נתיב נקודות, עם `""` לטבלה עצמה. גם בקשות הצבירה והקיבוץ מקבלות `where` ו-`field_args`, וה-proxy של gRPC מעל HTTP מקבל את כולם בגוף ה-JSON שלו.

מתודה שאינה חלק מהשירות של תפקיד הקורא משיבה `UNIMPLEMENTED`.

`grpc_reflection.v1alpha` מופעל לגילוי שירותים ללא proto מקומפל מראש. הרפלקציה מתארת לכל קורא את השירות של התפקיד שבשמו הוא פועל: אותו `.proto` שהתפקיד מוריד מ-`GET /data/proto/{role_id}`. היא מפרטת בשמם את שירות Provisa ואת שירות הרפלקציה, ומתארת את הקובץ של שירות Provisa.

קריאת רפלקציה מזוהה כמו כל קריאת gRPC אחרת. כשהאימות פעיל, התפקיד נגזר מאישורי הקורא. כשהאימות כבוי, ציינו את התפקיד ב-`x-provisa-role`; בפריסה שמשרתת יותר מארגון אחד, ציינו גם את הארגון ב-`x-provisa-org`. קריאה בלעדיהם נדחית עם `UNAUTHENTICATED`. כשהאימות כבוי, הרפלקציה נשארת מושבתת אלא אם הוגדר `server.grpc_allow_unsecured_reflection`.

```bash
grpcurl -plaintext -H 'x-provisa-role: analyst' localhost:50051 list
grpcurl -plaintext -H 'x-provisa-role: analyst' \
  -d '{}' localhost:50051 provisa.v1.ProvisaService/QueryOrders
```

שרת ה-gRPC עולה כאשר המודל שנטען בעת ההפעלה מגדיר שירות gRPC. מכאן כל קריאה מוגשת מהמודל שה-worker שלה מחזיק. טבלה שנרשמה או שונתה בזמן שהשרת פועל מוגשת ומתוארת [בתוך מרווח ההפצה](environments.md#changing-the-model-of-a-running-server).

#### RPCs לאגרגציה וקיבוץ {: #aggregate-and-group-by-rpcs }

כאשר לטבלה מוגדר `enable_aggregates`, ה-Proto שנוצר כולל שני RPCs נוספים לצד `Query{TypeName}`:

- **`Query{TypeName}Aggregate`** — מחזיר סקלרים אגרגטיביים עבור הטבלה (`count`; `sum`, `avg`, `stddev`, `variance` לכל עמודה מספרית; `min`, `max` לכל עמודה בת-השוואה)
- **`Query{TypeName}GroupBy`** — מחזיר שורה אחת לכל מפתח קיבוץ עם תת-שדות אגרגטיביים ובאופן אופציונלי, סקלרים של טבלת הבסיס ושורות ממד מצורף בשדה `nodes`

שניהם עוברים דרך אותו צינור צבירות של המהדר כמו שדות השורש `{field}_aggregate` ו-`{field}_group_by` של GraphQL, כך שאין מימוש צבירה נפרד.

**שדה `funcs`.** הודעת הבקשה מקבלת שדה מחרוזת-חוזרת בשם `funcs`. ערכים תקפים הם `count`, `sum`, `avg`, `stddev`, `variance`, `min`, ו-`max`. כאשר `funcs` מושמט, כל פונקציה ש-Schema חושף עבור אותה טבלה מתבקשת. כאשר מוגדר, רק הפונקציות הנקובות מופיעות. אם אף אחת מהפונקציות הנקובות אינה חלה על סוגי העמודות של הטבלה, השאילתה חוזרת ל-`count`.

**שדות `include_nodes` ו-`include`.** בקשות `Query{TypeName}GroupBy` יכולות להגדיר `include_nodes: true` כדי לכלול עמודות סקלריות של טבלת הבסיס בשדה `nodes` של כל שורה. השדה החוזר `include` נוקב בשמות שדות קשר Many-to-One שהעמודות הסקלריות שלהם מקוננות גם הן בתוך `nodes`. זה תואם את התנהגות `?includeNodes=` / `?include=` של JSON:API.

---

## מנהל התקן JDBC {: #jdbc-driver }

מנהל התקן ה-JDBC של Provisa (`provisa-jdbc-<release>.jar`) חושף את הקטלוג הסמנטי לכלי BI (Tableau, PowerBI, DBeaver).

**כתובת חיבור (Connection URL):** `jdbc:provisa://host:port`

תחומים ממופים ל-Schema-ים של JDBC. טבלאות משתמשות בכינוים (Aliases) הרשומים שלהן. עמודות משתמשות בכינויים וחושפות תיאורים כ-`REMARKS`. שיטות מטא-דאטה סטנדרטיות (`getPrimaryKeys`, `getImportedKeys`, `getExportedKeys`) חושפות קשרים סמנטיים כמטא-דאטה של PK/FK.

**תמיכת SQL:** `SELECT * FROM <alias> [WHERE col = 'value']`.

מנהל ההתקן מבקש הפניית Arrow IPC כברירת מחדל. תוצאות זורמות אצווה-אחר-אצווה (Batch-by-Batch) דרך `ArrowStreamReader`, מוגבל לאצווה אחת של רשומות בזיכרון.

---

## פורמט ארגומנט `orderBy` {: #orderby-argument-format }

הארגומנט `order_by` משתמש באובייקטי `{column: direction}` עם Enum כיוון בעל 6 ערכים:

```json
{
  "query": "{ orders(order_by: [{created_at: desc_nulls_last}]) { id created_at } }",
  "role": "admin"
}
```

כיוונים נתמכים: `asc`, `desc`, `asc_nulls_first`, `asc_nulls_last`, `desc_nulls_first`, `desc_nulls_last`.

---

## Subscriptions

Subscriptions מסוג SSE זמינים בכתובת `GET /data/subscribe/{table}`. מסירת ההתראות משתמשת בספק ניתן-להתקנה הנבחר לפי סוג מקור: מקורות PostgreSQL משתמשים ב-`LISTEN/NOTIFY`, מקורות MongoDB משתמשים ב-Change Streams, ומקורות Kafka משתמשים בקבוצות צרכנים. סינון RLS ואימות Schema חלים ללא תלות בספק. מקורות WebSocket ו-RSS נתמכים גם הם דרך אותה נקודת קצה.

---

## מילון עסקי {: #business-glossary }

מילון המונחים העסקי ממפה שמות שדות פיזיים, כפי שהם מופיעים במסדי הנתונים של המקור, לאוצר מילים אנושי משותף. כל עמודה שנרשמת במודל מקבלת מונח אוטומטית, כך שאף אחד לא צריך להזין שום דבר כדי למלא את המילון. אוצרים מוסיפים הגדרות, קשרים ומומחים מעל מה שהמערכת גוזרת.

### כיצד מונחים נגזרים {: #how-terms-are-derived }

כאשר Provisa רושמת או מעדכנת עמודות של טבלה, `normalize_term` (`provisa/core/glossary.py`) רץ על כל שם עמודה ומייצר ביטוי קנוני.

הנרמול מיישם חמישה כללים ברצף:

1. פיצול על גבולות camelCase ותווי הפרדה (`_`, `-`, `.`, `/`, רווח).
2. המרה לאותיות קטנות (Case-Fold).
3. הרחבת טבלת קיצורים קבועה (למשל `cust` → `customer`, `amt` → `amount`, `dt` → `date`, `id` → `identifier`, `key` → `identifier`, `guid` → `identifier`).
4. הסרת **אסימון Proxy** נגרר (`identifier`, `code`, `index`, או `reference`). עמודה הנקראת לפי המפתח או הקוד שלה מצביעה על המושג הבסיסי דרך ערך תחליף, כך שהמונח צריך להיות המושג עצמו. האסימון האחרון הנותר לעולם אינו מוסר.
5. הכשרת (Qualify) **ביטוי כללי מדי** בעזרת מושג הטבלה. כאשר הביטוי המנורמל המלא הוא מילת מאפיין חשופה (`name`, `identifier`, `date`, `location`, `message`, `first name`, `last name`, ודומיהם), המונח הופך ל-`<table concept> <phrase>`: `employees.first_name` → `employee first name`, `orders.id` → `order identifier`. מונח `name` אחד משותף לטבלאות לא קשורות היה ממזג משמעויות נבדלות; ההכשרה מחברת כל עמודה למושג המכיל אותה במקום זאת. מושג הטבלה הוא השם העסקי של הטבלה, מנורמל עם שם עצם יחיד ראשי (`order_lines` → `order line`).

עמודות פסאודו-Native-Filter (בקידומת `_nf_`, או כל עמודה הנושאת `native_filter_type`) הן מכניקת פרמטר-שאילתה ואינן גוזרות מונחים.

מכיוון ש-`id`, `key`, `pk`, ו-`sk` כולם מתרחבים ל-`identifier` לפני בדיקת ה-Proxy, שלושה שמות עמודה שונים פיזית נוחתים על אותו מונח בדיוק:

| שם פיזי | לאחר נרמול |
| --- | --- |
| `cust_id` | `customer` |
| `customerId` | `customer` |
| `CUSTOMER_KEY` | `customer` |
| `txn_amt` | `transaction amount` |

שלושת הראשונים מתכנסים למונח אחד. `transaction amount` שומר על שני האסימונים כי `amount` אינו ממלא מקום. עמודת `id` לבדה, בלי אסימונים לפניה, לא ניתנת לקיצור, ולכן היא מנורמלת ל-`identifier` והמונח לא נשאר ריק.

עמודות מפתח אינן מקבלות מונח מנורמל. כל עמודה של מפתח ראשי שמה את ההפניה שלה על מונח המחלקה של הטבלה שלה, וכל עמודה של מפתח זר מוצהר שמה את ההפניה שלה על המחלקה של טבלת היעד, יהיה שמה אשר יהיה. טבלה עם מפתח ללא מחלקה מציעה מחלקה בטיוטה, הקרויה על שם המושג שלה. ראו [אונטולוגיה](ontology.md#classes-properties-and-concepts) לתפקידים ולאופן שבו ממוקמים מפתחות.

### מחזור חיים {: #lifecycle }

מונחים **נגזרים מהשייכות לשכבה הסמנטית**. מאגר הטבלאות הוא נתיב הכתיבה היחיד: הוא מיישב את עמודות הטבלה בכל שמירה, ומסדיר את המונחים שמחיקה משאירה בלי הפניות.

**כאשר עמודה מתווספת:** Provisa מחפשת את המונח שלה לפי שם. אם המונח קיים, העמודה מקבלת הפניה אליו, ומונח שהפך למיושן כי איבד את העמודה האחרונה שלו מוחיה. אם לא קיים מונח עדיין, נוצר מונח בטיוטה.

**כשעמודה יוצאת** (שינוי סכמה או הסרת טבלה), ההפניה שלה נמחקת והמונח **מוסדר**. מונח שלא נאצר ושלא נשארו לו הפניות מוסר יחד עם הקשתות שלו. מונח שנאצר (בעל הגדרה, קשת, מומחה, תג או הוצאה משימוש) מסומן כמיושן ונשמר, וכך גם כל מונח שהסרתו תשאיר מושג בלי נתיב לנתונים.

לכל מונח סטטוס אחד: `draft`, `live`, `deprecated` או `retired`. הרשימה, הפרטים ותצוגת המטא נושאים אותו. אוצר משנה אותו רק דרך פעולות הסטטוס שלהלן; `PATCH` שקובע סטטוס נדחה. ראו [אונטולוגיה](ontology.md#status) למשמעות של כל סטטוס.

### נקודות קצה לאצירה (Curation) {: #curation-endpoints }

כל נקודות הקצה תחת `/admin/glossary` ודורשות ארגון מוגדר. קריאה דורשת את הזכות `glossary_read`, וכל שינוי דורש `glossary_rw`, בתוך הדומיינים שהקורא רשאי להגיע אליהם. כל שינוי מפעיל פרסום מטא-דאטה.

| שיטה | נתיב | תיאור |
| --- | --- | --- |
| `GET` | `/admin/glossary/terms` | רשימת מונחים, כל אחד עם ה-`status` שלו, ה-`grounding` שלו, `agent_visible` ומספר ה-`findings`. פרמטרי שאילתה: `q` (חיפוש שם/הגדרה), `include_deprecated` (ברירת מחדל `true`) |
| `GET` | `/admin/glossary/terms/{term_id}` | קבלת פרטי מונח: הגדרה, סטטוס, עיגון, Refs פיזיים, קשתות מוקלדות, מומחים, תגים, ועבור מונח `grounded_pending` הטיוטות שאישורן מעגן אותו (`pending_on`). `table_relationships` מפרט את הקשרים שהטבלאות שלו משתתפות בהם, כל אחד עם שמו, שני קצותיו והטבלה או טבלת הצומת שממנה הוא מגיע, עבור הטבלאות שהקורא רשאי לקרוא |
| `POST` | `/admin/glossary/terms` | יצירת מושג, מונח ללא עמודות או טבלאות |
| `PATCH` | `/admin/glossary/terms/{term_id}` | שינוי שם, קביעת ההגדרה, קביעת הדומיינים של מושג, או החלפת החרגת ייצוא |
| `DELETE` | `/admin/glossary/terms/{term_id}` | מחיקת מונח שאינו מחזיק עמודות |
| `POST` | `/admin/glossary/refs/move` | העברת ההפניה של עמודה אחת למונח אחר |
| `GET` | `/admin/glossary/terms/{term_id}/tables` | רשימת הטבלאות שבהן מעוגנת מחלקה |
| `POST` | `/admin/glossary/terms/{term_id}/tables` | עיגון טבלה במונח, כך שהוא הופך למחלקה של הטבלה |
| `DELETE` | `/admin/glossary/terms/{term_id}/tables/{table_id}` | ביטול עיגון של טבלה; המפתחות שלה חוזרים למחלקה המוצעת שלה |
| `POST` | `/admin/glossary/terms/{term_id}/approve` | אישור מונח טיוטה; הוא דורש הגדרה |
| `GET` | `/admin/glossary/approvable` | הטיוטות המוגדרות והמעוגנות שאתם רשאים לאשר יחד |
| `POST` | `/admin/glossary/approve` | אישור כמה טיוטות כאלה יחד: `{"term_ids": [...]}`. אחת שאינה טיוטה כזו דוחה את האצווה |
| `GET` | `/admin/glossary/terms/{term_id}/impact` | מה `action` (`approve`, `retire` עם `successor`, או `bind` עם `table_id` ו-`column_name` אופציונלי) ישנה, בלי לשנות דבר |
| `GET` | `/admin/glossary/stewardship` | המונחים ש-AI יכול לראות, מונחי `grounded_pending` שכל אחד ממתין לאישור אחד, והמונחים המאושרים שאינם מגיעים לנתונים |
| `POST` | `/admin/glossary/terms/{term_id}/deprecate` | סימון מונח מאושר כמיושן |
| `POST` | `/admin/glossary/terms/{term_id}/retire` | הוצאת מונח משימוש, תוך העברת העמודות או הטבלאות שלו למחליף |
| `POST` | `/admin/glossary/terms/{term_id}/restore` | ביטול הוצאה משימוש או סימון כמיושן שעשה אוצר |
| `GET` | `/admin/glossary/terms/{term_id}/applied-history` | העמודות והטבלאות של מונח שהוצא משימוש, כפי שהיו ב-commit שלפני הוצאתו משימוש |
| `GET` | `/admin/glossary/findings` | כל מונח עם ממצאים, והממצאים שלו |
| `POST` | `/admin/glossary/terms/{term_id}/edges` | הוספת קשת קשר מוקלדת בין שני מונחים |
| `DELETE` | `/admin/glossary/terms/{term_id}/edges` | הסרת קשת (פרמטרי שאילתה: `to_term_id`, `rel_type`) |
| `POST` | `/admin/glossary/terms/{term_id}/experts` | תיוג משתמש כמומחה או מחבר עבור מונח |
| `DELETE` | `/admin/glossary/terms/{term_id}/experts/{user_id}` | הסרת ייעוד מומחה/מחבר של משתמש |
| `GET` | `/admin/glossary/people` | חברי הארגון שמונח יכול לנקוב בהם כמומחה או כמחבר: `user_id`, `email`, `display_name`. דורש `glossary_rw`, לא `user_management` |
| `POST` | `/admin/glossary/terms/{term_id}/definition/generate` | ניסוח הגדרה עבור מונח אחד באמצעות מודל ה-AI של הארגון; מחזיר טקסט בלבד, ודבר אינו נשמר עד לשמירה |
| `POST` | `/admin/glossary/definitions/generate` | יצירה ושמירה של הגדרות עבור כל מונח ללא הגדרה; לעולם אינו דורס טקסט שנכתב על-ידי אדם |
| `POST` | `/admin/glossary/relationships/generate` | הצעה ושמירה של קשתות מוקלדות על-פני כל המילון באמצעות מודל ה-AI של הארגון |

התפקיד של מונח נגזר ממה שהוא מעגן, ולעולם אינו נקבע. `PATCH` או יצירה שקובעים `is_abstract` נדחים (`glossary.abstract_is_derived`).

**גוף `POST /admin/glossary/terms`:**

```json
{"name": "revenue", "definition": "Recognized net revenue after returns and discounts."}
```

**גוף `POST /admin/glossary/terms/{term_id}/edges`:**

```json
{"to_term_id": 42, "rel_type": "KIND_OF"}
```

ערכי `rel_type` תקפים: `KIND_OF`, `PART_OF`, `SYNONYM_OF`, `RELATED_TO`, `VALID_VALUE_OF`, `DERIVED_FROM`, `REPLACES`, `PREFERRED_TERM_FOR`, `TRANSLATION_OF`, `ANTONYM_OF`.

**גוף `POST /admin/glossary/terms/{term_id}/experts`:**

```json
{"user_id": "alice@example.com", "kind": "author"}
```

ערכי `kind` תקפים: `expert`, `author`.

**גוף `POST /admin/glossary/refs/move`:**

```json
{"table_id": 7, "column_name": "cust_id", "to_term_id": 12}
```

העברת הפניה מסדירה את המונח שאיבד אותה. השתמשו בזה כדי לאחד שני מונחים שהנרמול השאיר נפרדים, למשל כשמקור משתמש בקיצור לא סטנדרטי שטבלת ההרחבה לא מכסה.

העברה למחלקה נדחית (`glossary.term_is_class`), וכך גם העברה של עמודת מפתח, יהיה היעד אשר יהיה (`glossary.key_column_derived`, עם שם העמודה, הטבלה שלה והמחלקה שלה).

כשההעברה תסיר את `pii` מהעמודה, היא נדחית עם `409 tag.move_loses`, ומפרטת כל עמודה עם התגים שהיא מאבדת (`loses`) ומקבלת (`gains`). שלחו את ההעברה שוב עם `confirm_tag_loss` שמונה כל תג שאבד, או עם `carry_tags: true` כדי לשים את התגים שאבדו על המונח שאליו העמודה עוברת:

```json
{"table_id": 7, "column_name": "email", "to_term_id": 12, "confirm_tag_loss": ["pii"]}
```

הוצאה משימוש, ושמירה או מחיקה של קשר שמעבירות הפניות מפתח, מקבלות את אותם שני שדות.

מחיקת מונח שעדיין מחזיק עמודות מחזירה `400 glossary.invalid`, עם שמות הטבלאות. הוציאו אותו משימוש, או העבירו את העמודות שלו, תחילה. מחיקת מחלקה מבטלת תחילה את עיגון הטבלאות שלה, כך שהמפתחות שלהן חוזרים למחלקות המוצעות שלהן.

**גוף `POST /admin/glossary/terms/{term_id}/deprecate`:**

```json
{"reason": "Superseded by net revenue", "retire_on": "2026-12-31"}
```

`reason` חובה. `retire_on` אופציונלי ואינו יכול להיות בעבר; בתאריך הזה המתזמן של הארגון מוציא את המונח משימוש. רק מונח מאושר אפשר לסמן כמיושן.

**גוף `POST /admin/glossary/terms/{term_id}/retire`:**

```json
{"reason": "Merged into customer", "successor": 12}
```

`successor` חובה כשהמונח מחזיק עמודות או טבלאות. המחליף של תכונה חייב להיות תכונה או מושג, והמחליף של מחלקה מחלקה או מושג. העמודות של המונח, או הטבלאות שלו עם המפתחות שלהן, עוברות למחליף, שמקבל קשת `REPLACES` אל המונח שהוצא משימוש. התגובה מפרטת את שינויי התגים של כל עמודה שהועברה. כל דחייה היא `400` שמציין את הכלל: `glossary.reason_required`, `glossary.successor_required`, `glossary.successor_is_self`, `glossary.successor_retired` או `glossary.successor_role`.

**תגובת `GET /admin/glossary/findings`:**

```json
[
  {
    "term_id": 3,
    "term": "customer",
    "findings": [
      {
        "kind": "unlinked_tables",
        "code": "glossary.finding.unlinked_tables",
        "message": "the class is grounded in tables that same-entity relationships do not all join",
        "params": {"tables": "pg.public.customers, crm.public.contacts"}
      }
    ]
  }
]
```

הסוגים הם `unlinked_tables`, `class_and_attribute`, `tag_wrong_kind`, `retirement_blocked` ו-`no_data`. מונח ללא ממצאים אינו נכלל, וטיוטה פשוטה אינה ממצא. נקודת הקצה מדווחת ואינה משנה דבר.

**`PATCH /admin/glossary/terms/{term_id}` — שדה `export_excluded`:**

```json
{"export_excluded": true}
```

הגדרת `export_excluded` ל-`true` שומרת את המונח בחוץ מכל תמונות מצב (Snapshots) של ייצוא מטא-דאטה, יהיו ההפניות או התפקיד שלו אשר יהיו. הגדרתו בחזרה ל-`false` משיבה את המונח לתמונת המצב בפרסום הבא. נתוני אצירה (הגדרה, קשתות, מומחים) אינם מושפעים.

### אצירה בסיוע AI {: #ai-assisted-curation }

מודל ה-AI המוגדר של הארגון יכול לנסח הגדרות ולהציע קשתות קשר על-פני כל המילון בפעולה אחת. שתי הפעולות האגרגטיביות דורשות את הזכות `glossary_rw` וארגון מוגדר.

**`POST /admin/glossary/definitions/generate`**

עובר על כל מונח במילון, מדלג על אלה שכבר יש להם הגדרה, ומבקש ממודל ה-AI של הארגון לנסח הגדרה לכל אחד מהשאר. כל טיוטה נשמרת מיד, בלי שלב עריכה, בשונה מנקודת הקצה לטיוטה של מונח בודד (`POST /admin/glossary/terms/{term_id}/definition/generate`). הגדרה שאדם כתב לעולם לא נדרסת, כי מדלגים על מונח שיש לו הגדרה לפני כל קריאה למודל. הודעת פרסום אחת מכסה את כל האצווה.

תגובה:

```json
{"generated": 12}
```

`generated` היא ספירת המונחים שקיבלו הגדרה חדשה. היא אפס כאשר לכל מונח כבר יש אחת.

**`POST /admin/glossary/relationships/generate`**

שולח את רשימת המונחים המלאה למודל ה-AI של הארגון עם Prompt המפרט את עשרת סוגי הקשת המותרים (`KIND_OF`, `PART_OF`, `SYNONYM_OF`, `RELATED_TO`, `VALID_VALUE_OF`, `DERIVED_FROM`, `REPLACES`, `PREFERRED_TERM_FOR`, `TRANSLATION_OF`, `ANTONYM_OF`) ומבקש רק הצעות בטוחות. המודל מגיב עם מערך JSON; כל רשומה מאומתת לפני כל כתיבה: שמות מונח לא ידועים, קשתות-עצמיות (Self-Edges), וסוגי קשת מחוץ ל-Enum הסגור נשמטים בשקט. הצעות תקפות מוכנסות (Upserted) באופן אידמפוטנטי. הרצה חוזרת של הפעולה אינה משכפלת קשתות. התראת פרסום אחת מכסה את האצווה. נקודת הקצה מחזירה `{"added": 0}` מיידית כאשר המילון מכיל פחות משני מונחים לא-מוצאים-משימוש.

תגובה:

```json
{"added": 5}
```

`added` הוא מספר הקשתות שנכתבו. גם קשת שכבר הייתה קיימת נספרת: ה-upsert מצליח, אבל נתוני הקשת לא משתנים.

### כלי MCP `search_terms` {: #mcp-search_terms-tool }

```
search_terms(query, role=None, limit=25)
```

מחפש שמות והגדרות של מונחים עם התאמת תת-מחרוזת לא-תלוית-רישיות, עד `limit` תוצאות, בין מונחים מאושרים, בין שקשורים אליהם נתונים ובין שלא, וטיוטות מוגדרות על נתיב לנתונים שמחזיק מונח מאושר. לכל תוצאה יש `name`, `definition`, `status` (`approved` או `draft`), `grounding` (`grounded`, `grounded_pending`, או `not_grounded` כאשר אין נתונים הקשורים למונח, ואז ה-Refs, ה-`bindings` וה-`paths` שלו ריקים), Refs פיזיים (עם `source_id`, `schema_name`, `table_name`, `column_name`), `bindings`, `experts`, `domains` ו-`paths`. כל נתיב רץ מהמונח למטה עד המונח הראשון שמחזיק קישור. צעד הוא מונח בעל שם, `{term_id, name, status}`, או מונח לא מוגדר כ-`{hop}` אנונימי, שונה לכל מונח; קצה הנתונים מפרט גם את ה-`bindings` שלו.

השתמשו ב-`search_terms` לפני כתיבת SQL כדי למצוא כל שדה פיזי המייצג מושג לפי שם. לדוגמה, חיפוש `"order date"` מחזיר את המונח וכל עמודות `order_dt`, `orderDate`, `ORDER_DATE` על-פני כל טבלה רשומה.

### כלי הסטטיסטיקה של MCP {: #mcp-statistics-tools }

```
describe(sql, role=None)
correlate(sql, columns, method="pearson", role=None)
regress(sql, target, features, kind="linear", role=None)
compare(sql, value, group, role=None)
forecast(sql, time, value, horizon, seasonal_periods=None, role=None)
```

כל כלי מקבל מערך נתונים שמוגדר ב-`sql` ומריץ אותו דרך אותו צינור מנוהל שבו עובר `run_sql`, בתפקיד של הקורא: כללי שורות, מיסוך והשחרה חלים, SQL שהצינור דוחה נכשל כמו ב-`run_sql`, ותפקיד שהקורא אינו מחזיק נדחה. כל כלי מחזיר תוצאות, לעולם לא את השורות, יחד עם השיטה שבה השתמש וה-`n` שספר.

| כלי | מחזיר |
| --- | --- |
| `describe` | לכל עמודה: `count`,‏ `missing`,‏ `distinct`; למספר גם `mean`,‏ `sd`,‏ `min`,‏ `max` ו-`quantiles` (p0, p5, p25, p50, p75, p95, p100); `top_values` (חמשת השכיחים) |
| `correlate` | `matrix` המתאם מסוג `pearson` או `spearman` של ה-`columns` המספריות, על השורות השלמות בכולן, ואת ה-`n` הזה |
| `regress` | `kind="linear"`: `coefficients` של ריבועים פחותים (`estimate`,‏ `se`,‏ `p_value`),‏ `r_squared`,‏ `adj_r_squared`. ‏`kind="logistic"`: `target` בעל שני ערכים, `coefficients` של נראות מרבית, `pseudo_r_squared`,‏ `auc` ו-`positive_value`. משתנה טקסט הופך למציין אחד לכל ערך מלבד הראשון |
| `compare` | ה-`n`, ה-`mean` וה-`sd` של כל קבוצה; לשתי קבוצות מבחן t של Welch ‏(`t`,‏ `df`,‏ `p_value`) ו-d של Cohen; ליותר, ANOVA חד-כיווני (`f`,‏ `df_between`,‏ `df_within`,‏ `p_value`) ואטא בריבוע |
| `forecast` | ‏`horizon` נקודות אחרי ה-`time` האחרון, כל אחת עם `value`,‏ `lower` ו-`upper` (רווח חיזוי של 95%), בהחלקה מעריכית (ETS) עם שגיאה אדיטיבית, מגמה אדיטיבית מ-10 נקודות ועונתיות אדיטיבית כשניתן `seasonal_periods` |

המנוע מחשב את מה שהוא יכול על כל שורה שהתפקיד קורא: הספירות, הספירות הייחודיות, הממוצעים, סטיות התקן, המינימום והמקסימום של `describe`, וה-`n`, הממוצע והשונות של כל קבוצה עבור `compare`. מודל מותאם, והאחוזונים והערכים השכיחים של `describe`, קוראים לכל היותר `mcp.stats_max_rows` שורות (Admin → Settings → Limits; ברירת המחדל 100,000). כל תשובה שקוראת שורות מציינת `rows_read`,‏ `row_cap` ו-`truncated`, ומגבלת השורות של התפקיד עצמו מדווחת תחת `warnings`, כמו ב-`run_sql`.

כלי הסטטיסטיקה מחזירים תוצאות בלבד, ולכן השורות שמאחורי ניתוח לעולם אינן נכנסות להקשר של המודל: מזעור נתונים כברירת מחדל. בקרת הגישה היא שמגבילה את מה ש-AI יכול ללמוד. כדי להרחיק זהויות מהישג ידו, העניקו לתפקיד שהוא פועל בו רק את העמודות שאינן מזהות איש; תפקיד שיכול לקרוא עמודה יכול גם לצבור אותה, ואגרגטים על קבוצות קטנות עדיין יכולים לזהות אנשים. ראו [אבטחה](security.md#statistics-over-mcp).

### ייצוא מטא-דאטה {: #metadata-export }

גרף מונחי המילון נכלל בכל `MetadataSnapshot` שנבנה על-ידי `build_snapshot`.

הייצוא מיישם את אותם מסננים כמו שאר תמונת המצב:

- רק מונחים מאושרים מתפרסמים, כל אחד עם העיגון שלו (`grounded`, `grounded_pending` או `not_grounded`), שנשפט על העמודות והטבלאות שמתפרסמות.
- עמודה מתפרסמת כשהיא עוברת גם את מסנן **Data Product** (דגל `data_product` של הטבלה חייב להיות `true`) וגם את מסנן העמודה **הטכנית** (עמודות המתויגות `technical` נשמרות בחוץ). מונח שכל ההפניות שלו נשמרות בחוץ כך נשמר בחוץ איתן.
- מושג מאושר מתפרסם עם העיגון שלו, `not_grounded` כשהוא אינו מגיע לאף מונח שמתפרסם.
- מונח המסומן `export_excluded` נשמר בחוץ לחלוטין.
- מונח מאושר שאוצר סימן כמיושן מאז מתפרסם עם ה-`status`, ה-`status_reason` וה-`retire_on` שלו, כדי שכל קטלוג ימפה אותו לסימון ההתיישנות שלו.
- קשת בין שני מונחים מתפרסמת רק כאשר שני מונחי הקצה מתפרסמים.

כל מתאם ספק מפרסם את גרף המונחים באופן מקורי, למכל מילון ש-Provisa הוא הבעלים שלו ויוצר אותו באופן אידמפוטנטי. במילון קטלוג קיים לא נוגעים:

| ספק | מכל | מונחים | קשרים | הוצאה משימוש |
| --- | --- | --- | --- | --- |
| Apache Atlas | "Provisa Glossary" (API מילון) | מונחי מילון, הגדרה על `longDescription` | KIND_OF → `isA`, SYNONYM_OF → `synonyms`, RELATED_TO/PART_OF → `seeAlso` | סמן `[DEPRECATED]` ב-shortDescription |
| Atlan | מילון Provisa לפי qualifiedName יציב | `longDescription` (לעולם לא ה-`userDescription` הערוך-אנושית) | אותו מיפוי Atlas | `certificateStatus = DEPRECATED` |
| DataHub | `urn:li:glossaryNode:provisa.<org>` | Aspect מסוג `glossaryTermInfo` לכל מונח | KIND_OF → Inherits, PART_OF → Contains (הפוך), RELATED_TO/SYNONYM_OF → מונחים קשורים | Aspect הוצאה משימוש; שינויי שם עוקבים אחר סוקצסיה של URN |
| OpenMetadata | מילון Provisa דרך `/v1/glossaries` | PUT ממופתח-fqn, שינויי שם PATCH-מקושרים-מחדש לפי UUID שמור | KIND_OF → היררכיית הורה ילידית, SYNONYM_OF → `synonyms`, אחרים → `relatedTerms` | `entityStatus` |
| Collibra | תחום מסוג-מילון "Provisa Glossary" | נכסי Business Term דרך Import API | סוגי יחס Business Term ילידיים | סטטוס נכס |

מה שקובע הוא הקישור, לא השם. מזהה הספק של כל מונח שפורסם נשמר ב-`catalog_bindings` תחת ה-URN של המונח (`provisa://<org>/terms/<name>`), ו-Provisa משנה או מוחק פריט מילון בצד הספק רק כשהוא מחזיק בקישור הזה, או כשהפריט נמצא במכל ש-Provisa יצר. פריט מילון בלי קישור של Provisa הגיע מהמערכת החיצונית ולעולם לא נוגעים בו. עדכונים קוראים וממזגים, כך ששדות ש-Steward הוסיף למונחים של Provisa עצמו נשמרים, ושום דבר לא נמחק כשמונח יוצא מתמונת המצב. כל מונח נושא את התפקיד שלו (מחלקה, תכונה או מושג) כתכונה של המונח: `provisaRole` בתכונות המותאמות של DataHub, תכונה מותאמת ב-OpenMetadata, המאפיינים הנוספים של המונח ב-Atlas, ב-Purview וב-Atlan, והמאפיין `Provisa Role` ב-Collibra. ב-DataHub לצומת של Provisa בארגון יש צומת בן לכל תפקיד, בשמות Classes, Properties ו-Concepts. ל-OpenMetadata אין צומת מילון מלבד מונח, ולכן כל תפקיד הוא מונח קבוצה שמכיל את המונחים העליונים של התפקיד, ומונח עם הורה `KIND_OF` נשאר מתחת להורה הזה. Provisa גם מקצה כל מונח לנתונים שהוא מציין. מונח מחלקה מוקצה לטבלאות המפורסמות שהוא מעגן, מונח תכונה לעמודות המפורסמות שלו, ומושג לשום דבר. כל הקצאה נכתבת כהקצאה האוטומטית של הקטלוג עצמו ומיוחסת ל-Provisa: תווית `Automated` ב-OpenMetadata, שיוך מונח המיוחס לשחקן של Provisa ב-DataHub, הקצאה סמנטית שהמקור שלה הוא Provisa ב-Atlas וב-Atlan, וקשר שיצר המשתמש של Provisa ב-Collibra. Provisa מוסיף ומבטל רק אותן, כך שהקצאה שעשה Steward לעולם לא מוסרת ולא משוכפלת. הקצאה לא מבוטלת בגלל שבקשה נכשלה. ב-Collibra ההקצאות עוברות דרך ה-API של הקשרים ולא דרך ה-Import API, כי הייבוא היה מחליף את הקשרים מאותו סוג של Steward. ב-Collibra במיוחד, ה-Import API מחליף את מה שהוא מקבל, והבטיחות נשענת על הכלה: המטען מציין רק נכסים בתוך תחום המילון של Provisa וקשרים רק בין מונחים של Provisa, כך שמילוני ה-Stewards והקשרים שלהם מחוץ להישג יד.

---

## מוצרי נתונים {: #data-products }

מוצר נתונים מקבץ טבלאות המתפרסמות יחד לצריכה, בבעלות תחום אחד בלבד. שדות עוקבים אחר אוצר המילים של ODPS (Open Data Product Standard) במקום שבו כבר קיים ל-Provisa מקור האמת. ה-UI המנהל חושף מוצרי נתונים תחת **Admin → Data Products**.

### יכולות {: #capabilities }

| יכולת | מעניק |
| --- | --- |
| `data_product_read` | גישת קריאה לשדה השאילתה `data_products` ולעמוד הניהול של מוצרי נתונים. מוזרע כברירת מחדל ל-`org_admin`, `analyst`, `developer`, ו-`modeler`. |
| `data_product_rw` | מוטציות יצירה ומחיקה. מפעיל את בקרות New / Edit / Delete ב-UI. |

### Admin GraphQL

כל פעולות מוצר הנתונים עוברות דרך `POST /admin/graphql`.

**שאילתה:**

```graphql
query {
  data_products {
    id
    domain_id
    name
    owner_role
    team_role
    purpose
    limitations
    usage
    version
    status
    sla
    support
    custom_properties
  }
}
```

דורש `data_product_read`.

**יצירה או עדכון:**

```graphql
mutation {
  create_data_product(input: {
    id: "customer_360"
    domain_id: "sales"
    name: "Customer 360"
    owner_role: "data-product-owner"
    team_role: "sales-analytics"
    purpose: "Single view of a customer across all touchpoints."
    status: "active"
    version: "1.0.0"
  }) {
    success
    message
  }
}
```

`create_data_product` מבצע Upsert: קריאה עם `id` קיים מעדכנת את הרשומה. דורש `data_product_rw`.

**מחיקה:**

```graphql
mutation {
  delete_data_product(id: "customer_360") {
    success
    message
  }
}
```

מחיקת מוצר מנקה את `product_id` מכל טבלת חבר, ומסירה את חברותן. דורש `data_product_rw`.

### Schema של שדות {: #field-schema }

| שדה | סוג | נדרש | הערות |
| --- | --- | --- | --- |
| `id` | `String` | כן | מזהה יציב קריא-מכונה, למשל `customer_360` |
| `domain_id` | `String` | כן | התחום הבעלים. טבלאות חבר חייבות לשתף `domain_id` זה — אי-התאמות נדחות בעת שמירה |
| `name` | `String` | כן | שם תצוגה |
| `owner_role` | `String` | לא | תפקיד האחראי למוצר זה; נבדל מ-Steward התחום |
| `team_role` | `String` | לא | תפקיד שבעליו מתחזקים מוצר זה יום-יום; מתפענח לפרטים |
| `purpose` | `String` | לא | מה מוצר זה מפרסם ומדוע |
| `limitations` | `String` | לא | אילוצים, הסתייגויות או החרגות ידועים |
| `usage` | `String` | לא | כיצד לצרוך מוצר זה |
| `version` | `String` | לא | למשל `1.2.0` |
| `status` | `String` | לא | למשל `proposed`, `active`, `deprecated`, `retired` |
| `sla` | `String` | לא | התחייבויות רמת שירות כפרוזה, כי מוצר משתרע על פני מספר טבלאות ו-SLA מובנה לא יכול לנקוב באופן חד-משמעי איזה חבר הוא מתאר |
| `support` | `String` | לא | הנחיית תמיכה בטקסט חופשי |
| `custom_properties` | `JSON` | לא | מטא-דאטה במפתח-ערך שרירותי שאינו מכוסה על-ידי השדות הסטנדרטיים |

שני שדות נוספים קיימים במודל אבל לא נחשפים ב-`DataProductType` / `DataProductInput`. הם ייחודיים ל-Snowflake Horizon Catalog:

| שדה | הערות |
| --- | --- |
| `support_contact` | אימייל או כתובת URL; נדרש עבור קובצי רשימת ארגון של Horizon Catalog |
| `publish` | `true` לפרסום רשימות Horizon מיידית; רשימות חדשות ברירת מחדל DRAFT |

### חברות טבלה {: #table-membership }

טבלה מצטרפת למוצר נתונים כשהשדה `product_id` שלה מוגדר בטופס העריכה של הטבלה. הבורר מציע רק מוצרים שה-`domain_id` שלהם תואם לתחום של הטבלה, כך שלטבלה בתחום `marketing` לעולם לא יוצע מוצר בתחום `sales`.

פקודות באותו תחום יכולות להיות משויכות גם הן כחברות.

### מסנן ייצוא מטא-דאטה {: #metadata-export-filter }

`build_snapshot` מיישם `data_products_only=True` עבור כל פרסום קטלוג. טבלאות ללא `product_id` נשמרות בחוץ מתמונת המצב, יחד עם קשתות הקשר, קשתות ה-Lineage, ותגי הממשל שלהן. מקורות ותחומים מתפרסמים תמיד. מונחי מילון מתפרסמים רק כאשר לפחות אחד מה-Refs הפיזיים שלהם שייך לטבלה מיוצאת (חברת-מוצר).

מוצר בלי חברים מיוצאים לא מקבל רשומה בתמונת המצב, כי רישום בלי חברים היה מציג את המוצר לקטלוג באופן שגוי.

### תמיכת מוצר נתונים לפי יעד קטלוג {: #data-product-support-by-catalog-target }

`MetadataSnapshot.data_products` מגיע לכל מתאם, אך רק מתאמים שהפלטפורמה שלהם בעלת מושג מוצר-נתונים ילידי מפרסמים אותו כישות בפני עצמה; השאר מפרסמים את טבלאות החבר (שכבר סוננו כאמור) ללא קיבוץ מוצר.

| יעד | ייצוג מוצר נתונים |
| --- | --- |
| Snowflake Horizon | כל מוצר הופך ל-`SHARE` מעל הכתובות הפיזיות של טבלאות החבר שלו, עטוף ב-`CREATE ORGANIZATION LISTING` פנימי — Data Product ילידי של Horizon Catalog. `publish=true` מפעיל את הרשימה מיידית; אחרת היא נוחתת כ-DRAFT. |
| BigQuery Dataplex | כל מוצר הופך לרשימת Analytics Hub דרך `/v1/dataProducts`. |
| OpenMetadata | כל מוצר הופך לישות `DataProduct` ילידית (`/api/v1/dataProducts`), עם בעלות נגזרת-תחום. |
| DataHub | כל מוצר הופך לישות `dataProduct` ילידית (`urn:li:dataProduct:...`) עם Aspects `dataProductProperties`/בעלות משלה. |
| Collibra | כל מוצר הופך לנכס מסוג קהילת `Data Product`, מקושר לטבלאות החבר שלו דרך יחס `Data Product groups Table`. |
| Atlan | מתפרסם כניחוש typedef מותאם `DataProduct` — ל-Atlan אין שם סוג יציב מתועד למושג זה, כך שהמיפוי הוא במיטב המאמץ. |
| Apache Atlas | מתפרסם כ-typedef מותאם `provisa_data_product` עם יחס `provisa_data_product_members` — ל-Atlas אין סוג ישות מוצר-נתונים ילידי. |
| OpenLineage | אין ישות נפרדת; טבלאות חבר נושאות Facet מותאם `provisa_data_product` הנוקב במוצר הבעלים. |
