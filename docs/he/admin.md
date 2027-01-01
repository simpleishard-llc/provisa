# Admin API

ה-admin API הוא נקודת קצה של Strawberry GraphQL בכתובת `POST /admin/graphql` ‏. היא מחייבת תפקיד superuser או admin ‏ והיא נפרדת מנקודת הקצה של GraphQL לנתונים.

## אימות {: #authentication }

העבירו את אישורי הגישה שלכם בכותרת `Authorization` באמצעות ספק האימות הרגיל של Provisa ‏:

```yaml
Authorization: Bearer <token>
```

גישת admin ממושלת על ידי היכולת `admin` המוקצית לתפקיד.

### אסימוני גישה אישיים {: #personal-access-tokens }

אסימון גישה אישי מתקבל בכל מקום שבו מתקבל אסימון bearer, כולל נקודת קצה זו. אתם מנפיקים ומבטלים את שלכם, כי אסימון הוא פרטי ההתחברות של מי שמחזיק בו. לכן הוא נמצא בפרופיל שלכם בממשק הניהול, לצד עזיבת ארגון ומחיקת החשבון. מנהל לעולם לא מנפיק אסימון בשם מישהו אחר.

| נתיב | השפעה |
| ------- | -------- |
| `POST /auth/tokens` | הטבעת אסימון עבור הקורא. גוף: `name`, `scopes` (התפקידים שהאסימון רשאי לפעול בהם, לפחות אחד), ואופציונלית `expires_in_days` ‏(1–366). התגובה היא המקום היחיד שבו הסוד מופיע אי פעם |
| `GET /auth/tokens` | האסימונים הפעילים של הקורא בארגון זה: קידומת התצוגה, השם, חותמות זמן של מחזור החיים, וה-hash המזהה אסימון לצורך ביטול. לעולם לא אישור גישה עובד |
| `DELETE /auth/tokens/{token_hash}` | ביטול אחד מאסימוני הקורא. ‏404 כשהוא אינו שלו או כבר בוטל |

ה-`scopes` של אסימון הם שמות תפקידים. כל אחד חייב להיות תפקיד שאתם מחזיקים בו כשאתם מנפיקים; scope שאינכם מחזיקים בו נדחה ונרשם כאירוע אבטחה, ואסימון בלי scopes אינו מונפק. האסימון פועל רק כ-scope שאתם עדיין מחזיקים בו, בכל פרוטוקול: הוא לעולם אינו מגיע לתפקיד אחר שלכם, ו-scope שהתפקיד שלו אבד חדל לעבוד. ביטול קורה גם במשתמע. הסרת חברות ארגון של משתמש מבטלת את אסימוניו עבור אותו ארגון. ראו [מודל אבטחה](security.md#personal-access-tokens) עבור אישור הגישה עצמו.

## יכולות {: #capabilities }

### ניהול תצורה {: #config-management }

הורידו את התצורה הרצה הנוכחית:

```http
GET /admin/config
```

מחזיר את `config.yaml` המלא כקובץ YAML. העלו תצורה חדשה:

```http
PUT /admin/config
```

‏Provisa מאמתת את ה-YAML, טוענת מחדש קטלוגים ומייצרת מחדש סכמות. השינוי מגיע לכל worker של שרת פועל [בתוך מרווח ההפצה](environments.md#changing-the-model-of-a-running-server). ב-production, [פרסו את השינוי והפעילו מחדש](environments.md#changing-a-production-model).

### הגדרות זמן ריצה {: #runtime-settings }

קראו וכתבו הגדרות פלטפורמה בזמן ריצה מבלי לערוך את קובץ התצורה:

```http
GET  /admin/settings
PUT  /admin/settings
```

משטח ההגדרות מכסה הפניית תוצאות גדולות, דגימה ומגבלת שורות כברירת מחדל, ‏TTL של מטמון תגובות, מוסכמת שמות, מעקב אוטומטי אחר FK בקשרים, ‏DSN של מאגר המטריאליזציה, זיכרון מנוע הפדרציה (`jvm_heap_gb`, `query_max_memory`, `query_max_memory_per_node`, `query_max_total_memory`, `fault_tolerant_execution`, `fault_tolerant_task_memory`, `exchange_spool_dir`), ואת מלוא משטח הכוונון של צינור המעקב של OpenTelemetry ‏. גם מגבלות מעבר של GraphQL מרוחק והגדרות שכבה חמה / מטמון קריאה חשופות.

כרטיס **שרתי מחברים** מציין, עבור כל מחבר בעל שרת מצורף (File Crawler, SharePoint, Salesforce, ServiceNow, Cloud Inventory, Splunk, AskAmerica), תיקייה המכילה חבילת שרת שנבנתה עבור מארח זה (`connectors.<connector>.bundle_dir`, משתנה סביבה `PROVISA_PGWIRE_BUNDLE_<CONNECTOR>`). ריקה — שרת המחבר נשלף מה-release הקבוע של `simpleishard-llc/calcite`. מוגדרת — התיקייה משמשת כפי שהיא: ה-launcher שלה חייב להיות ב-`bin/pgwire-<connector>`, ותיקייה ללא מפעיל זה מונעת הפעלת שרת המחבר עם שגיאה המזכירה את ההגדרה — ה-release אינו נשלף במקומו. ההגדרה נקראת בכל פעם שמופעל שרת של מחבר.

**מספרים עשרוניים ב-JSON.** `responses.exact_decimals`, בכרטיס **Responses** של Admin → Settings, אומר איך מספר עשרוני נכתב בתשובת JSON. הוא מגיע כבוי.

| `responses.exact_decimals` | `numeric(10,2)` שמחזיק 12.5 | מה לקוח עושה |
| --- | --- | --- |
| כבוי | `12.50` | קורא אותו כמספר. לקוח שקורא מספרים כ-double, כמו JavaScript, מעגל אותו מעבר לכ-15 ספרות. |
| מופעל | `"12.50"` | קורא את הספרות המדויקות, וממיר את המחרוזת במקום שבו הוא צריך מספר. |

הספרות זהות בשני המקרים: אלה ש-PostgreSQL כותב, עם האפסים של קנה המידה של העמודה ובלי מעריך. `NaN` והאינסופים הם מחרוזות בשניהם. הצורה חלה על GraphQL, `/data/sql`, Cypher על HTTP, REST, JSON:API וזרמי האירועים, ברמה העליונה ובתוך אובייקטים ורשימות מקוננים. סכמת ה-GraphQL ומסמכי ה-OpenAPI מצהירים על מספר עשרוני כ-`Float` או `number` כשההגדרה כבויה, וכ-`String` או `string` כשהיא מופעלת, ולכן צריך לייצר מחדש לקוחות שנוצרו מהם אחרי שינוי.

אלה שומרים על הצורה שלהם:

- OData ו-RDF כותבים את הצורה שהתקנים שלהם קובעים.
- gRPC, Bolt, Arrow Flight ו-pgwire לא עונים ב-JSON ואינם משתנים.
- JSON שה-SQL שלכם בונה (`to_json`, `json_build_object`, `json_agg`) הוא של PostgreSQL.
- תוצאה של כלי MCP כותבת מספר עשרוני כ-double הקרוב ביותר אליו כל עוד ההגדרה כבויה.
- צומת או קשר ששאילתת Cypher מחזירה בשלמותם (`RETURN n`) כותבים את המאפיינים שלהם כמספרים בשני המקרים. `RETURN n.amount` פועל לפי ההגדרה.

שינוי חל על הבקשה הבאה, ותשובה שנשמרה במטמון תחת ערך אחד לא ניתנת לעולם תחת האחר. Admin → Settings מבקש מכם לאשר אותו. במקום שאף אחד לא מתחבר בו (`auth.provider: none`), קבעו אותו בקובץ התצורה או עם `PROVISA_EXACT_DECIMALS`:

```yaml
server:
  responses:
    exact_decimals: true
```

מצב האבטחה, `security.mode` (`standard` | `high`), מוחל בהפעלה מחדש:

```http
GET  /admin/security
PUT  /admin/security
```

שיוכי מודלי AI, רישום מודלי ה-embedding והווקטורים ומגבלת הקצב של NL נכנסים לתוקף בבקשה הבאה, בלי הפעלה מחדש:

```http
GET  /admin/ai-models
PUT  /admin/ai-models
```

**כתובת ה-hub של Hugging Face.** `embedding.hub_endpoint` נוקב ב-hub של Hugging Face שממנו מורד מודל embedding מקומי. ברירת המחדל שלו היא `https://huggingface.co`. מאחורי חומת אש, הגדירו אותו ל-mirror בתוך הרשת שלכם. הוא נמצא בכרטיס Network and TLS של Admin → Settings, ואפשר להגדיר אותו גם עם משתנה הסביבה `HF_ENDPOINT` או תחת `embedding.hub_endpoint` בקובץ התצורה:

```yaml
embedding:
  hub_endpoint: https://hf-mirror.internal.example.com
```

ערך ששמור ב-Admin → Settings גובר על `HF_ENDPOINT`, שגובר על קובץ התצורה. ההגדרה נקראת בכל הורדת מודל, ולכן שינוי חל על ההורדה הבאה בלי הפעלה מחדש. מודל שכבר הורד ונטען אינו נשלף שוב כל עוד השרת רץ.

**מודל שהספרייה שלו חסרה עוצר את ההפעלה.** כל התקנה נושאת את sentence-transformers, הספרייה שעליה רץ מודל embedding מסוג `huggingface`. בלעדיה, קובץ תצורה שרושם מודל `huggingface` ב-`vector_models` עוצר את ההפעלה, והשגיאה נוקבת במודל:

```text
The embedding model sentence-transformers/all-MiniLM-L6-v2 uses the huggingface provider, which needs the vector extra (module sentence_transformers is not installed): pip install 'provisa[vector]'.
```

התקינו את התוסף שהיא נוקבת בו, והוסיפו ב-Linux `--extra-index-url https://download.pytorch.org/whl/cpu`, או הסירו את המודל מ-`vector_models`. הבדיקה רצה בין אם המודל מופעל ובין אם לא.

לשונית ההצפנה בממשק הניהול גוזרת את רשימת הספקים שלה חיה ממרשם ההצפנה; ספקים שאינם זמינים מופיעים אך אינם ניתנים לבחירה.

`GET`/`HEAD /health` ו-`GET /setup/status` לעולם לא דורשים אימות. הם עוקפים את דרישת `Authorization: Bearer` גם כשמוגדר ספק אימות.

### מנוע פדרציה {: #federation-engine }

קראו או שנו באיזה מנוע הפריסה משתמשת:

```http
GET  /admin/federation-engine
PUT  /admin/federation-engine
```

‏`GET` מחזיר את מפתח המנוע הפעיל ואת שדות התצורה שהוא זקוק להם. `PUT` מקבל גוף עם `engine` (המפתח) וכל שדה ספציפי למנוע; הבחירה נשמרת לתצורת הפלטפורמה ונכבלת באתחול השירות הבא.

### עורך קשרים {: #relationship-editor }

רשימת קשרים:

```graphql
query {
  relationships {
    id
    sourceTableId
    targetTableId
    sourceColumn
    targetColumn
    cardinality
    materialize
  }
}
```

יצירת קשר. מזהה שכבר קיים נדחה; קשר משתנה עם `updateRelationship`, שמקבל את אותו קלט:

```graphql
mutation {
  createRelationship(input: {
    id: "orders-to-customers"
    sourceTableId: "orders"
    targetTableId: "customers"
    sourceColumn: "customer_id"
    targetColumn: "id"
    cardinality: "many_to_one"
  }) {
    success
  }
}
```

הצהרה על קשר מגובה junction:

```graphql
mutation {
  createRelationship(input: {
    id: "pets-bonded-pair"
    sourceTableId: "pets"
    targetTableId: "pets"
    sourceColumn: "id"
    targetColumn: "id"
    cardinality: "one-to-many"
    viaTable: "pet_companions"
    viaSourceColumn: "pet_id"
    viaTargetColumn: "companion_pet_id"
    viaTypeColumn: "companion_type"
    viaTypeValue: "bonded pair"
    viaLabelSource: "column"
  }) {
    success
  }
}
```

טבלת קישור מוצהרת כקשת; Provisa לעולם לא מגלה אחת כזו. `viaTable` מציין טבלה רשומה. שתי עמודות המפתח שלה נושאות את הקשת, וכל עמודה אחרת הופכת לתכונה של הקשר, שאפשר לסנן כמו כל שדה. `viaTypeColumn` / `viaTypeValue` מפצלים טבלת צומת אחת לכמה סוגי קשתות. לדוגמה, שורות של `pet_companions` שבהן `companion_type` הוא `bonded pair`, `littermate` או `shares enclosure` נותנות שלושה קשרים נפרדים על אותו זוג טבלאות.

`viaLabelSource` קובע מאין מגיע השם החשוף, ו-Cypher מקבל כל צורה באותיות גדולות עם קווים תחתונים. `column` משתמש ב-`viaTypeValue` (`BONDED_PAIR`), `table` בשם של טבלת הצומת עצמה (`PET_COMPANIONS`), ו-`fixed` ב-`alias` המוצהר. טבלת צומת שמוצהרת כך היא קשת. Provisa מוריד אותה מתוויות הצמתים, ולכן היא לעולם לא מופיעה כגלולת צומת בממשק הגרף.

קשרו שתי טבלאות באמצעות code resolver. `@query` בקוד מחליט אילו שורות מתאימות (ראו [code resolvers](code-sources.md#code-resolvers)). Provisa שומרת materialized view של ההתאמות, קשר junction דרכו (הקשת של Cypher), ושני קשרים רגילים אליו ממנו (הרמות של GraphQL), שנשמרים, משתנים ומוצאים משימוש כאחד:

```graphql
mutation {
  createCodeResolver(input: {
    id: "store_regions"
    resolver: "stores_in_regions"
    sourceTable: "stores"
    sourceColumn: "id"
    sourceMatch: "store_id"
    targetTable: "regions"
    targetColumn: "id"
    targetMatch: "region_id"
  }) {
    success
    message
  }
}
```

`updateCodeResolver` מקבל את אותו קלט ומשנה את הקבוצה. `retireCodeResolver(id: "store_regions")` מוציא משימוש את ה-view ושלושת הקשרים שלו. `codeResolvers` מפרט את הקבוצות בשימוש. כל קשר של קבוצה נושא את המזהה שלה ב-`codeResolver`, ו-`updateRelationship`, `deleteRelationship`, `updateTable`, `deleteTable` ו-`setTableDraft` דוחים אובייקט של קבוצה ונוקבים בו.

### גילוי קשרים {: #relationship-discovery }

דיאלוג הגילוי בעמוד Relationships מוצא מועמדי join מבניים משמות העמודות של הטבלאות שלכם ומהצהרות מפתח זר, ואז מדרג אותם לפי חוזק הראיות. הריצו אותו על דומיין, על טבלה או על כל הנכס.

ריצה עוברת על כל זוג עמודות שהיא מוצאת בתוך הדומיינים שנבחרו. כל זוג נענה ומקבל ציון. הזוגות היחידים שנשארים בחוץ הם אלה שכבר רשומים כקשר ואלה שריצה קודמת סימנה לא להמליץ עליהם שוב. אף כלל אחר אינו מוריד זוג מהתוצאות.

כל שורה מציגה ארבעה מספרים. Key match הוא חפיפת ערכי המפתח: החלק מהערכים השונים של עמודה אחת שנמצא בעמודה האחרת. המדידה הזו רצה כשאילתה מנוהלת אחת לכל זוג דרך צינור הגישה של Provisa. כללי השורות, המסכות וההסתרה של התפקיד שלכם חלים. רק הבדיקה שצירוף עוקב אחר קשר מאושר מוותרת עבור שאילתות המועמד האלה, כי לזוג המועמד אין עדיין קשר. זוג שהטבלאות שלו אינן ניתנות לקריאה לתפקיד שלכם נשאר בלי ציון ואומר למה; הוא אינו עוצר את שאר הריצה.

Confidence הוא הדירוג של המודל עצמו, ריק במקום שהמודל לא נקב בזוג. Jev הוא הציון מחדש של Jev, ריק במקום שאין מפתח Jev מוגדר. Score הוא הממוצע ההנדסי של המספרים שיש לזוג, ולכן "לא" חזק מהמודל או מ-Jev מוריד key match חזק. רק Score מסדר את הרשימה ומחליט אילו שורות מתחילות מסומנות לקבלה. שני סוגי שורות לעולם אינם מתחילים מסומנים: אחת שקיבלה ציון מה-key match שלה לבדו, ומקרה צירוף מקרים סביר, שבו שתי העמודות הן מזהי המספרים השלמים של הטבלאות שלהן (`id` או `<table>_id`), כל ערך שנקרא שונה, והמודל לא נקב בזוג. שתי טבלאות שהמזהים שלהן סופרים שניהם מ-1 חופפות כך בלי שיש ביניהן קשר כלשהו.

התוצאה היא רשימה רגילה. כברירת מחדל היא מציגה זוגות עם Score של 10% ומעלה, ולכל עמודה, מהציון והעוצמה ועד שמות העמודות המתאימות, יש מסנן משלה. שנו את סף ה-Score או כל מסנן אחר כדי לצמצם את התצוגה. כל שורה מציגה מה שהראיות מצאו; steward מקבל מועמד כדי לרשום אותו כקשר, או דוחה אותו כדי להשאיר אותו מחוץ לריצות עתידיות.

**היקף.** הגילוי עובד בתוך התחומים שנבחרו כרגע במסנן התחומים. מה שהוא בודק ומה שהוא מציע מוגבל לתחומים האלה.

**API.** הפעלת ריצה:

```bash
curl -X POST http://localhost:8001/admin/discover/relationships \
  -H "Content-Type: application/json" \
  -d '{"scope": "domain", "domain_id": "sales", "kinds": ["foreign_keys", "semantics"]}'
```

קבלת מועמד:

```bash
curl -X POST http://localhost:8001/admin/discover/candidates/{id}/accept \
  -H "Content-Type: application/json" \
  -d '{"name": "orders_to_customers"}'
```

### Introspection של סכמה {: #schema-introspection }

עיינו בטבלאות מפורסמות בכל המקורות:

```graphql
query {
  tables {
    id
    sourceId
    columns {
      columnName
      unmaskedTo
    }
    writeGrants {
      role
      operation
      columns
      rows
      check
      presets { column source name value }
    }
  }
}
```

### בדיקת תלויות עמודה {: #column-dependency-check }

לפני שמירת עריכת טבלה המשנה את שם הכינוי ב-SQL של עמודה או מוחקת עמודה, שאלו מה עוד
מפנה אליה:

```graphql
query {
  columnDependents(tableId: "42", renamed: ["order_total"], removed: ["legacy_code"]) {
    columnName
    dependents { kind name detail breaksOn }
  }
}
```

שינוי שם של alias שובר כל רכיב שנכתב מול השם החשוף: views, MVs, ביטויי מדדים, פרדיקטים של RLS וחוזי DQ. מחיקת עמודה שוברת גם אותם, ובנוסף את הרכיבים ששומרים את `column_name` הפיזי, כלומר קשרים, קישורי מילון מונחים ושיוכי תגיות. `breaksOn` אומר איזה מהם. דף הטבלאות מריץ בדיקה זו בשמירה ומציג את התוצאה בתיבת דו-שיח מייעצת. ב-[Lineage](lineage.md) מוסבר מה השאילתה מכסה ומה לא.

### ניהול תצוגות {: #view-management }

רישום תצוגה ממוטריאלת:

```graphql
mutation {
  registerTable(input: {
    viewSql: "SELECT o.id, o.amount, c.name FROM orders o JOIN customers c ON o.customer_id = c.id"
    mvRefreshInterval: 300
    materialize: true
  }) {
    success
  }
}
```

הפעלת רענון ידני:

```graphql
mutation {
  refreshMv(mvId: "orders-with-customers") {
    success
  }
}
```

### רישום מקורות גרף {: #graph-source-registration }

רשמו מקור Neo4j או SPARQL ואת הטבלאות שלו עם API הניהול של GraphQL, כמו שעושים הטפסים Sources ו-Register Table. כל טבלה נושאת את השאילתה שמייצרת את השורות שלה.

**Neo4j:**

```graphql
# 1. Register the Neo4j source
mutation {
  createSource(input: {
    id: "graph"
    type: "neo4j"
    host: "neo4j"
    port: 7473
    database: "neo4j"
    username: "reader"
    password: "${secret:graph_password}"
    federationHintsJson: "{\"use_https\": \"true\"}"
    cacheTtl: 300
  }) {
    success
    message
  }
}
```

`use_https` הוא תיבת הסימון HTTPS של הטופס. אם משמיטים אותו, הבקשות והאישורים שהן נושאות עוברים ב-http רגיל. מקור שמוצהר בתצורה מקבל אותו תחת `federation_hints`, או כתובת `https://` כ-`base_url` שלו, אבל לא את שניהם.

```graphql
# 2. Preview a Cypher query (validates scalar projections)
query {
  neo4jPreview(
    sourceId: "graph"
    cypher: "MATCH (p:Person) RETURN p.name AS name, p.age AS age"
  ) {
    rows
    columns { name dataType }
    error
  }
}
```

```graphql
# 3. Register a table
mutation {
  registerTable(input: {
    sourceId: "graph"
    domainId: "people"
    schemaName: "neo4j"
    tableName: "people"
    queryTemplate: "MATCH (p:Person) RETURN p.name AS name, p.age AS age"
    cacheTtl: 300
    columns: [
      { name: "name", dataType: "text", visibleTo: ["analyst"] }
      { name: "age", dataType: "integer", visibleTo: ["analyst"] }
    ]
  }) {
    success
    message
  }
}
```

**SPARQL:** אותן קריאות עם `type: "sparql"`, כתובת נקודת הקצה כ-`host`, ושאילתת `SELECT` כ-`queryTemplate` של הטבלה. התצוגה המקדימה שלה היא `sparqlPreview(sourceId, query)`.

`updateSource` שמשנה את הכתובת או את האישורים מעביר כל טבלה שכבר רשומה על המקור. אף אחת לא נרשמת שוב.

לאחר הרישום, טבלאות מופיעות בסכמת GraphQL וניתנות לשאילתה כמו כל מקור אחר.

### ייבוא Hasura / DDN ‏ {: #hasura-ddn-import }

המירו פרויקט Hasura v2 או Hasura DDN קיים לתצורת Provisa דרך ממשק הניהול (Admin ← הגירות) או ה-API, מבלי ששום דבר ינחת עד שתאשרו זאת.

```http
POST /admin/import/hasura/preview
POST /admin/import/hasura/apply
```

**תצוגה מקדימה** ממירה את הארכיון שהועלה ומחזירה את ה-`config_yaml` המוצע, רשימת אזהרות, וסיכום של מה שנמצא (ספירות של מקורות, דומיינים, טבלאות, עמודות, תפקידים, קשרים ו-RLS). שום דבר אינו נכתב למסד הנתונים של הדייר. גוף הבקשה:

```json
{
  "filename": "my-hasura-project.zip",
  "content_b64": "<base64-encoded archive>",
  "flavor": "auto",
  "domain_map": {"public": "sales"},
  "source_overrides": {}
}
```

‏`flavor` הוא `"auto"` ‏(מזוהה ממבנה הארכיון), `"hasura_v2"`, או `"ddn"`.

**יישום** טוען את ה-YAML שבדקתם, וערכתם אם רציתם, לארגון הפועל. הוא משתמש באותו נתיב טעינה חמה כמו `PUT /admin/config`. גוף הבקשה: `{"config_yaml": "<yaml string>"}`.

התצוגה המקדימה לעולם אינה שומרת את ה-YAML הממיר במטמון בצד השרת; היישום לוקח את ה-YAML שאתם מספקים, ולכן מה שמיושם הוא בדיוק מה שנסקר.

### חילופין עם Apache Ossie ‏ {: #apache-ossie-interchange }

‏Provisa פועלת הדדית עם Apache Ossie ‏(incubating) כגבול ייבוא/ייצוא.

```http
GET  /admin/ossie
POST /admin/ossie/import
```

**ייצוא** (`GET /admin/ossie`) בונה את מסמך ה-YAML של Ossie מהמודל המנוהל החי בכל בקשה. שום דבר לא נשמר במטמון, ולכן המסמך לעולם לא מיושן. התגובה היא `text/yaml` עם כותרת `Content-Disposition: attachment`. המסמך הוא מודל אחד עם `version`, `name`, `datasets`, `relationships` ו-`metrics` בשורש. טבלאות הופכות לאובייקטי `dataset`, עמודות לאובייקטי `field`, וקשרים ממופים לאובייקטי `relationship` של Ossie. מודל בלי טבלה נדחה עם `422`.

**ייבוא** (`POST /admin/ossie/import`) מקבל מסמך Ossie ב-YAML או ב-JSON ומזהה את הפורמט בעצמו. הוא מנתח את המסמך ומחזיר כאובייקט JSON רישומים מוצעים של טבלאות, קשרים ומדדים. שום דבר לא נרשם. הוא קורא רק את צורת המסמך השטוחה, ומסמך שעוטף את המודל שלו ב-`semantic_model` נדחה. בממשק הניהול, מסך הסקירה מאפשר לכם לקבל או לקצץ הצעות לפני שמשהו משתנה.

### אחסון אובייקטים {: #object-storage }

מנהל ארגון קורא את טביעת האחסון של הארגון:

```http
GET  /admin/org-storage
```

`GET` מדווח כמה מקצבת האחסון של הפלטפורמה הארגון מנצל.

מנהל פלטפורמה מקצה אחסון משלו לארגון:

```http
GET  /admin/platform/orgs/{org_id}/storage
PUT  /admin/platform/orgs/{org_id}/storage
```

`PUT` רושם את ה-DSN של האחסון של הארגון עצמו (מוצפן במנוחה). `GET` לעולם אינו מחזיר אותו. לאחר שנקבע, המטריאליזציות של הארגון נוחתות בדלי שלו עצמו ואינן נספרות עוד מול קצבת הפלטפורמה. שליחת `storage_url: null` מנקה זאת ומחזירה את הארגון למאגר הפלטפורמה.

### הצפנת ארגון {: #org-encryption }

קבעו או סבבו את מפתח ההצפנה במנוחה של הארגון:

```http
GET  /admin/org-encryption
PUT  /admin/org-encryption
```

`GET` מחזיר את טביעת האצבע, המזהה והמקור של המפתח, ולעולם לא חומר מפתח. `PUT` קובע או מחליף את המפתח. ספקו `key_b64` (32 בתים גולמיים, בקידוד base64) כדי להביא מפתח משלכם, או השמיטו אותו ו-Provisa ייצור אחד. אין מחיקה, כי הוצאת המפתח האחרון משימוש הייתה משאירה כל מטען שהוא עטף בלתי קריא.

## GraphiQL

ה-admin API מגיע עם GraphiQL בכתובת `GET /admin/graphql` בדפדפן. השתמשו בו כדי לעיין בסכמת ה-admin המלאה ולנסות קריאות.

## לוח הניהול {: #admin-dashboard }

הדף הראשון תחת Admin אומר לכם אם יש משהו לתקן ואיך משתמשים במערכת. המתג בראש הדף קובע את התקופה ל-24 השעות, 7 הימים או 30 הימים האחרונים.

**Needs attention** מופיע רק כשיש על מה לפעול. הוא מזהיר שמאגר הביקורת אינו מקבל רשומות, שרשומות חסרות או עדיין ממתינות להזנה, או שלפריסה יש מנהל פלטפורמה יחיד. לכל אזהרה יש כפתור שפותח את הדף שבו מתקנים אותה.

ל-**System health** יש אריח למנוע הפדרציה, למסד המטא-דאטה, למטמון, ללולאה שמרעננת Materialized Views ולפרוטוקולים. אם פרוטוקול נעצר, האריח שלו נוקב בו. אריח מקשר לפרטים שלו, והטבלה המלאה נמצאת מתחת.

**Model** סופר את המקורות, התחומים, הטבלאות, התצוגות, הקשרים, התפקידים וכללי האבטחה ברמת השורה שלכם.

**Use** משווה את התקופה לזו שלפניה:

| כרטיס | מה הוא מציג |
| --- | --- |
| שאילתות | כמה הצהרות רצו, עם עמודה לכל שעה |
| שיעור פגיעות במטמון | חלק הקריאות הניתנות לשמירה במטמון שהמטמון ענה עליהן, והשאילתה שהחטיאה אותו הכי הרבה פעמים |
| זמן שאילתה באחוזון ה-95 | הזמן שבתוכו הסתיימו 95% מההצהרות, והמקור האיטי ביותר |

הנתונים האלה מגיעים מיומן הביקורת של השאילתות. כל עוד היומן הזה כבוי אין מה לספור, והכרטיסים אומרים זאת. קריאתם דורשת את הזכות `observability`, ותוכנות יכולות לקבל אותם מ-`GET /admin/dashboard/usage?period=7d`.

## תצוגות ניהול בדומיין ops ‏ {: #ops-domain-management-views }

כל התקנה זורעת שמונה views של SQL בדומיין המובנה `ops`. הם חושפים את יומן הביקורת של השאילתות כטבלאות מנוהלות. אתם שואלים אותם דרך SQL (pgwire), GraphQL ו-Cypher, תחת אותם כללי גישה לדומיין, RLS והסתרה כמו כל טבלה עסקית.

‏`org_admin` מיועד כאוצר דומיין ה-ops בזמן הזריעה, ולכן הדומיין לעולם אינו מופיע כפער ממשל ב-`stale_metadata`.

| תצוגה | על מה היא עונה |
| --- | --- |
| `usage_ranking` | ספירת שאילתות ומשתמשים ייחודיים לכל טבלה רשומה; טבלאות ללא פגיעות עולות כמועמדות להוצאה משימוש |
| `deprecated_usage` | כל גישה לטבלה או עמודה הנושאת את התגית `deprecated`, מה שמראה את הצרכנים הפעילים החוסמים הסרה בטוחה |
| `pii_access` | כל גישה לטבלה או עמודה הנושאת את התגית `pii`: מי שאל אותה, תחת איזה תפקיד, על פני איזה ממשק |
| `policy_denials` | כל ניסיונות הגישה שהממשל דחה (HTTP 401/403) |
| `surface_mix` | ספירת שאילתות יומית ומשתמשים ייחודיים לכל ממשק פרוטוקול (SQL, ‏GraphQL, ‏Cypher, ‏gRPC וכו') |
| `query_health` | ספירת שגיאות יומית והשהיה ממוצעת/מרבית לכל ממשק |
| `stale_metadata` | טבלאות ועמודות שחסר להן תיאור; דומיינים שחסר להם אוצר |
| `join_hotspots` | זוגות טבלאות הנשאלים יחד לרוב, כמועמדים למטריאליזציה או למטמון |

הרזולוציה נעצרת ברמת הטבלה. יומן הביקורת רושם `table_ids`, והעמודות שהשאילתה קראה אינן נרשמות. טקסט השאילתה מוצפן ואינו מופיע באף אחד מה-views כאן; רק נתיב הפענוח המורשה של הניהול יכול לקרוא אותו.

תפקיד זקוק לגישה לדומיין `ops` לפני שתצוגות אלה נראות. הענקו אותה באותה דרך שבה אתם מעניקים גישה לכל דומיין אחר.

```sql
-- Which tables have never been queried?
SELECT table_name, domain_id
FROM ops.usage_ranking
WHERE query_count = 0;

-- Who accessed PII-tagged data in the last 7 days?
SELECT user_id, role_id, source, pii_column, logged_at
FROM ops.pii_access
WHERE logged_at >= CURRENT_DATE - INTERVAL '7 days'
ORDER BY logged_at DESC;

-- Where does traffic originate by protocol?
SELECT source, day, query_count, distinct_users
FROM ops.surface_mix
ORDER BY day DESC, query_count DESC;
```

מכיוון שה-views הם טבלאות מנוהלות, אפשר לכתוב את אותן שאילתות ב-GraphQL או ב-Cypher.

## מציג הדוחות {: #reports-viewer }

מציג הדוחות נמצא ב-`/admin/reports`. תפקידים ללא היכולת `observability` אינם יכולים להגיע אליו.

הפאנל השמאלי מונה כל טבלה רשומה בדומיין `ops`, ממוינת לפי כינוי. שמונת תצוגות הניהול הזרועות מופיעות שם אוטומטית. לחצו על דוח כלשהו כדי לטעון אותו במציג הנתונים הממושל מימין.

**הוספת דוח מותאם.** הכפתור "Add report" פותח תיבת דו-שיח שבה אתם נותנים שם, תיאור אופציונלי ומשפט SELECT. השמירה רושמת את ה-view כטבלה נגזרת מנוהלת בדומיין `ops`. היא מקוטלגת, עם בקרת גישה, וניתנת לשאילתה מכל ממשק, לצד ה-views שנזרעו.

**מחיקה.** סמל הפח מופיע רק עבור דוחות מותאמים. תצוגות ניהול זרועות אינן ניתנות למחיקה מממשק זה.

### למה משמשות תגיות {: #what-tags-are-for }

תגית היא תווית בעלת שם שאתם מחילים על אובייקט במודל: מקור, דומיין, טבלה, עמודה, קשר, command, עמודת פלט של command, מוצר נתונים, מונח מילון, כלל שורה, תפקיד, מדד או סוכן, או על מסמך ספרייה או אחד מהסעיפים שלו. היא רושמת איזו התחייבות האובייקט נושא, מי אחראי עליו ובאיזה מצב הוא נמצא. כל הקצאה יכולה להחזיק סיבה, סעיף מדיניות מצוטט, תפוגה ופרמטר.

**תהליכי עבודה אד הוק.** תגית תהליך עבודה היא קבוצה מסודרת של שלבים, שכל אחד נושא אחראי. הקצאת התגית לאובייקט מציבה את האובייקט בשלב הראשון. האחראי משלים אותו והאובייקט עובר לבא. השלבים רושמים מי פעל, מתי והערה, כך שההיסטוריה היא מסלול הביקורת של תהליך העבודה. דוגמה: תהליך `pending-steward-review` עם שני שלבים, `open` ואז `reviewed`. החילו אותו על כל טבלה שחסר לה בעלים בדומיין. דוח התגיות מציג כל טבלה בשלב הנוכחי שלה ומסמן את אלה שעברו את המועד.

**עקיבות מדיניות.** הגדרה של תגית יכולה לצטט את הסעיף במסמך הספרייה שמצדיק את קיום התגית, וכל הקצאה יכולה לצטט למה התגית הזו שייכת לאובייקט מסוים. כשהטקסט של הסעיף המצוטט משתנה אחרי שהציטוט נעשה, הציטוט מסומן לסקירה. דוגמה: תגית ממשל `customer-data` שהגדרתה מצטטת סעיף 2.1 של מדיניות סיווג הנתונים שלכם. הקצו אותה ל-`customers.email`. כשסעיף 2.1 מתוקן, `meta.tag_citations` מסמן את הציטוט כ-`drifted`, ו-`meta.policy_coverage` מפרט כל עמודה וטבלה שנמצאות תחת סעיף המדיניות הזה.

**מצב פיתוח.** תגיות הן נתונים הניתנים לשאילתה. תגית מחזור חיים `needs-docs` על עמודה שמונח המילון שלה חסר מופיעה ב-`tags_report` לצד כל הקצאת תגית אחרת. שאלו אותה ב-SQL, שאלו את Polly, או עברו אליה מטבלה בחוקר Cypher.

**מציאת טבלאות לפי תגית.** בדפים Tables ו-Views, הקלידו `tag:NAME` בתיבת הסינון כדי לקבל רשימה של הטבלאות שנושאות תגית: `tag:fact`, `tag:entity_links`, `tag:pii`. נמצאות גם תגיות ש-Provisa גוזרת וגם תגיות שאנשים מקצים, על הטבלה או על כל אחת מהעמודות שלה. שימו `-` לפני כדי להשאיר את הטבלאות האלה בחוץ, ו-`or` בין שני פריטים כדי לקבל כל אחד מהם. תפריט התגיות שליד התיבה כותב את הטקסט הזה בשבילכם. בחרו תגית כדי להוסיף אותה ובחרו אותה שוב כדי להסיר. **Not generated** מוסיף `-tag:entity_links -tag:library`, מה שמשאיר בחוץ את התצוגות ש-Provisa מייצרת.

### דוח תגיות {: #tags-report }

השתמשו ב-`tags_report` כדי לעקוב אחר התקדמות תהליכי עבודה, לעקוב אחר מצב פיתוח ולמצוא אובייקטים שחסרות בהם תגיות נדרשות או שציטוטים סטו בהם.

ל-`tags_report` יש שורה אחת לכל תגית על כל אובייקט. יש לו גם שורה לכל תגית נדרשת שחסרה באובייקט מסוג שהתגית חלה עליו. Polly ולקוחות MCP קוראים את אותן שורות מטבלת ה-meta בשם `meta.tag_instances`. הדוח מכסה תגיות שמישהו הקצה, תגיות שעמודה יורשת ממונח המילון שלה, תגיות ש-Provisa גוזרת ממצב הרישום של אובייקט, ואת סעיפי הספרייה שכל אחת מהן מצטטת. אישורים, שערים והאנשים שמאחורי כל תגית אינם בו, והוא מציג את המצב הנוכחי בלבד.

כל שורה נושאת את סוג האובייקט, המזהה, הדומיין והבעלים שלו. שמו מגיע מטבלת השמות של בניית המודל האחרונה, והוא ריק לסוגים שהטבלה הזו אינה נוקבת בהם, כמו תפקידים. השורה נושאת גם את ההגדרה של התגית, האם התגית נדרשת, והאם ההקצאות שלה חייבות לצטט סעיף בספרייה. שורה מוקצית מוסיפה את הפרמטר, הסיבה, התפוגה, המטרה, תאריך הסקירה, ומי הקצה אותה ומתי.

העמודה `via` אומרת איך התגית הגיעה לאובייקט. `assigned` פירושו שמישהו שם אותה שם. `inherited` פירושו שמונח המילון של העמודה נושא אותה. `derived` פירושו ש-Provisa מחשבת אותה ממצב הרישום של האובייקט, כמו עבור `fact`. `missing` מסמן תגית נדרשת שהאובייקט חסר.

Provisa מחשבת את עמודות הציטוט ואת הסטטוס בכל פעם שאתם קוראים את הדוח ואינה שומרת אף אחד מהם. `citations_broken` סופר סעיפים מצוטטים שאינם קיימים עוד. `citations_drifted` סופר סעיפים שהטקסט שלהם השתנה אחרי שצוטטו. `citation_missing` נכון כשהתגית דורשת ציטוט ולהקצאה אין. `expired` נכון משעבר תאריך התפוגה. שורה עם אחד מאלה, שורת `missing`, או שהגדרת התגית שלה מצטטת סעיף ששונה, מקבלת את הסטטוס `needs attention`, ו-`status_reason` מפרט למה. כל שורה אחרת היא `clean`.

אתם רואים שורה בדיוק כשניהול התגיות היה מראה לכם את ההקצאה הזו. תגית על טבלה, עמודה, קשר, command, מוצר נתונים או כלל שורה דורשת כל דומיין שהאובייקט נוגע בו. תגית על דומיין דורשת את אותו דומיין. תגית על מקור דורשת אחד מהדומיינים המותרים של המקור, אם הוא נוקב באיזשהו. תגית על מונח מילון או על מסמך ספרייה נקראת כפי שהמונח או המסמך נקראים. תגית על כלל שורה דורשת גם את הזכות `access_config`. תגית על תפקיד דורשת `user_management`, אלא אם התפקיד הוא שלכם. תגית על מדד דורשת שרשימת התפקידים של המדד תנקוב בתפקיד שלכם.

קבצו לפי `base_tag_id` כדי לראות את האיכות של כל תגית, או לפי `domain_id` או `object_key` כדי לראות מה דורש תשומת לב שם.

### קוראים של מסמך ספרייה {: #readers-of-a-library-document }

הקוראים של מסמך הם התחומים שבהם הוא נקרא. תפקידים שקוראים אחד מהתחומים האלה קוראים את המסמך ונשענים עליו. Whole organization עומד בפני עצמו ברשימה.

בדף הפרטים של המסמך, בורר Readers מציע רק את התחומים שבהם אתם מחזיקים בזכות לרשום טבלאות. שנו את הקבוצה שם ושמרו, והעריכה חלה מיד.

צריכים תחום מחוץ לקבוצה הזו? בחרו **Request a change of readers** ובחרו את הקבוצה המלאה שהמסמך צריך לקבל. הבקשה הולכת למנהלי הארגון ומופיעה בעמוד Requests. כשמנהל מאשר אותה, הקבוצה החדשה חלה על אותו מסמך, שמשמר את המזהה שלו.

### תגיות, סעיפי ספרייה ואובייקטים {: #tags-library-sections-and-objects }

שאלו את ארבע התצוגות האלה כדי לעקוב אחר אילו סעיפי מדיניות מושלים באילו אובייקטים, ולמצוא אילו ציטוטים דורשים תשומת לב אחרי שמסמך עודכן.

ארבע טבלאות meta מחברות את ספריית ההפניות למודל. אתם שואלים אותן דרך SQL, GraphQL או Cypher כמו כל טבלת meta אחרת, ו-Polly ולקוחות MCP קוראים אותן באותו אופן.

ב-`meta.library_documents` יש שורה אחת לכל מסמך ספרייה: הכותרת, המקור, הסטטוס והתחומים שבהם הוא נקרא.

ב-`meta.tag_citations` יש שורה אחת לכל ציטוט של מסמך ספרייה או סעיף. `citer` הוא `definition` כשהגדרה של תגית מצטטת את המקום, ו-`assignment` כשהקצאת התגית לאובייקט מצטטת אותו. שורה של הקצאה נוקבת באובייקט כמו `tag_instances`. `state` הוא `current`, `drifted` כשהטקסט של הסעיף השתנה אחרי שצוטט, או `broken` כשהסעיף או המסמך נעלמו. `needs_review` נכון לכל מצב שאינו `current`.

ב-`meta.section_tags` יש שורה אחת לכל תגית על מסמך או על סעיף בו. `section_heading` ו-`section_page` ריקים כשהתגית על המסמך כולו. השורה נושאת את הסיבה, התפוגה, המטרה ותאריך הסקירה של ההקצאה.

ב-`meta.policy_coverage` יש שורה אחת לכל נתיב ממסמך או מסעיף לאובייקט. העמודה `link` אומרת איך הנתיב עובר:

| `link` | הנתיב |
|---|---|
| `shared tag` | הסעיף נושא תגית שגם האובייקט נושא. |
| `tag cites it` | ההגדרה של תגית שהאובייקט נושא מצטטת את הסעיף. |
| `assignment cites it` | ההקצאה של התגית לאובייקט מצטטת את הסעיף. |

כל שורת כיסוי נוקבת באובייקט לפי סוג, מפתח, מזהה, שם, דומיין וטבלה, כמו `tag_instances`, כש-`via` אומר איך התגית הגיעה לאובייקט. נתיב של ציטוט נושא גם את מצב הציטוט ב-`citation_state`.

אתם רואים מסמך, וכל שורה עליו, רק במקום שאתם קוראים את המסמך הזה. שורה שנוקבת באובייקט דורשת גם שתקראו את התגית על האובייקט הזה, לפי הכלל שדוח התגיות משתמש בו. ציטוט של הגדרת תגית דורש את המסמך לבדו.

כדי למצוא את העמודות הרלוונטיות למסמך 12:

```sql
SELECT DISTINCT object_name, column_key, link, section_heading
FROM meta.policy_coverage
WHERE document_id = 12 AND object_kind = 'column'
ORDER BY object_name, column_key;
```

כדי למצוא את התגיות שהגדרתן מצטטת סעיף ששונה:

```sql
SELECT tag_id, document_title, section_heading, section_page, state
FROM meta.tag_citations
WHERE citer = 'definition' AND state <> 'current';
```

ב-GraphQL וב-Cypher, מסמך מגיע לשורות הכיסוי, לתגיות הסעיפים ולציטוטים שלו, וכל אחד מאלה מגיע בחזרה למסמך. שורת כיסוי וציטוט מגיעים גם לשורת ה-`tag_instances` שלהם, לתגית שלהם, ולטבלה ולעמודה הרשומות שהאובייקט הוא או שייך להן. כך אפשר ללכת ממסמך לכיסוי שלו ומשם לכל עמודה. סעיף מתויג מגיע לאובייקטים שמכוסים ממנו. טבלה, עמודה והקצאת תגית מגיעות לנתיבים שמכסים אותם.

אותה הליכה ב-SQL:

```sql
SELECT DISTINCT c.column_key, p.link
FROM meta.library_documents d
JOIN meta.policy_coverage p ON p.document_id = d.id
JOIN meta.table_columns c ON c.column_key = p.column_key
WHERE d.title = 'Privacy policy';
```

## תצוגה מקדימה של טבלה {: #table-preview }

הרחיבו שורת טבלה כלשהי בעמוד הטבלאות. הקטע **Identity** מציג קישור אחד לכל משטח שאילתה שהטבלה חשופה בו, בסמלים שאתם רואים בקטע Access של מוצר נתונים ובחלונית הפרטים של הקשר. כל קישור פותח את עורך Explore של אותו משטח עם שאילתה מוכנה להרצה על הטבלה, במגבלת שורות, עם השמות שהתפקיד רואה. משטח שהטבלה אינה חשופה בו אינו מציג קישור.

הכפתור **Preview** פותח מודאל ברוחב 90% עם הנתונים הממושלים החיים של הטבלה.

טבלאות המגובות ב-APIs עם פרמטרי נתיב נדרשים חוסמות תצוגה מקדימה עד שערכים אלה מסופקים. טופס מוטבע אוסף כל פרמטר נדרש לפני שהשאילתה הראשונה רצה; פרמטרי שאילתה אופציונליים מופיעים באותו טופס.

## מציג נתונים ממושל {: #governed-data-viewer }

אותו רכיב מציג מפעיל את מודאל התצוגה המקדימה ואת מציג הדוחות. התנהגותו זהה בשני ההקשרים.

**דפדוף בצד השרת.** כל עמוד הוא `SELECT *` ממושל משלו עם `LIMIT 101 OFFSET n`. 100 שורות מופיעות בכל עמוד; ה-101 מאותת אם קיימות עוד. מערך הנתונים המלא לעולם אינו נטען לדפדפן.

**מסננים ומיונים מודחפים למטה.** לכל כותרת עמודה יש שדה סינון. מונח סינון הופך לפרדיקט `WHERE LOWER(CAST(col AS VARCHAR)) LIKE LOWER('%term%')`, ולחיצת מיון יוצרת פסוקית `ORDER BY`. שניהם רצים במסד הנתונים. מסנן על טבלה של מיליארד שורות סורק את המקור, וטווחו לעולם לא מוגבל לעמוד של 100 השורות שלפניכם.

**קיבוץ רב-שכבתי.** סמל ה-Layers בכל כותרת עמודה מחליף את מצב שילובה של אותה עמודה בקיבוץ. עמודות הקיבוץ מובילות את ה-`ORDER BY` כך שחברי קבוצה נוחתים באותו עמוד כמו הכותרת שלהם על פני גבולות עמוד. עמודות מפתח ראשי מצורפות כשובר-שוויון יציב. שורות כותרת קבוצה ניתנות לכיווץ; כיווץ מסתיר חברים מבלי להנפיק שאילתה חדשה.

**בחירות מתמידות.** הגדרות סינון, מיון וקיבוץ נשמרות ב-`localStorage` תחת `provisa.grid.table:<domain>.<table>` ומשוחזרות בביקור הבא.

**ייצוא.** הורידו את העמוד הנוכחי כ-CSV, או העתיקו אותו ללוח כטקסט מופרד-טאבים. הייצוא מכסה את העמוד הנראה בלבד.
