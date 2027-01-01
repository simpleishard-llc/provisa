# פקודות {: #commands }

פקודה היא פונקציה רשומה ומנוהלת שמכניסה חישוב חיצוני תחת הממשל, הביקורת וה-lineage של Provisa. מנוע הפדרציה מטפל ב-SQL באופן טבעי. פקודה מכסה את החישוב ש-SQL לא יכול לבטא, כמו מיקרו-שירות העשרה, מודל Python, סקריפט shell או פרוצדורה מאוחסנת טבעית של מסד הנתונים. אתם רושמים אותה פעם אחת, וכל ממשק לקוח (GraphQL, SQL דרך pgwire, REST, Arrow Flight, gRPC, Bolt/Cypher) יכול לקרוא לה תחת ממשל זהה.

פקודות הן אחת הדרכים לכתוב לוגיקה עסקית ב-Provisa. ראו [לוגיקה עסקית ב-Provisa](business-logic.md).

פקודה היא **RPC ממושל**. הקלטים והפלטים שלה מוצהרים, מוגדרי טיפוס, מאומתים, נעקבים ומחוברים ל-lineage. לשלב ETL מאולתר, לקריאת curl לא מנוהלת או לתת-תהליך אין דבר מכל זה.

כל פקודה מחזירה ערכת נתונים (dataset) — רשימה של שורות מוקלדות. השורות של מוטציה מתארות מה השתנה. פקודה שהוצהרה בלי עמודות פלט מחזירה ערכת נתונים ריקה.

## סוגי מימוש {: #implementation-kinds }

אלה ערכי ה-`impl_kind` שרושמים לרוב:

| `impl_kind` | תעבורה |
| --- | --- |
| `source_procedure` | פרוצדורה מאוחסנת טבעית על מקור רשום |
| `source_operation` | פעולת כתיבה של מקור OpenAPI, GraphQL מרוחק או gRPC, המועברת כפי שהיא (ראו [פעולת כתיבה של מקור מרוחק](#a-remote-sources-write-operation)) |
| `source_query` | שפת השאילתות של המקור עצמו: pipeline אגרגציה של MongoDB, או SQL טבעי על מקור רלציוני (ראו [SQL טבעי על מקור רלציוני](#native-sql-on-a-relational-source)) |
| `script` | תת-תהליך מקומי המוזן JSON ב-stdin, קורא JSON מ-stdout |
| `http` | נקודת קצה HTTP/S; ‏גוף בקשה JSON, תגובה JSON |
| `grpc` | ‏gRPC unary; גשר JSON נטול proto |
| `python` | קריאה של Python בתוך התהליך (`module:attr`) |

`script` ו-`python` הם קוד מארח. הם רצים על המארח של השרת עצמו, ופריסה מתירה אותם רק כשהמפעיל שלה מפעיל קוד מארח (ראו [קוד מארח](#host-code)).

המיעון (ה-`name` וה-`function_name` בקטלוג) מנותק מה-`binding` (תעבורה
ומיקום). החליפו את ה-binding והממשל, ה-Data Lineage וחוזי הקורא של הפקודה יישארו
ללא שינוי.

## סוגי ארגומנטים {: #argument-kinds }

כל ארגומנט מצהיר על `arg_kind`:

| `arg_kind` | התנהגות |
| --- | --- |
| `column_value` | סקלר; מועבר ישירות במטען הבקשה |
| `table_ref` | עצל; Provisa מעבירה את שם הטבלה; השירות מביא את הנתונים |
| `result_set` | להוט; Provisa קוראת את היחס ושולחת את שורותיו |

פקודות `http` ו-`grpc` **חייבות** להצהיר על ארגומנט `table_ref` או `result_set` אחד לפחות.

ארגומנט יחס שניתן כטבלה מציין אותה בשמה הלוגי, ה-`schema.table` שבו משפט SQL קורא אותה (למשל `pet_store.pets`). טבלת `result_set` נקראת דרך הצינור המנוהל בתור התפקיד הקורא, כך שמסנני השורות, המסכות ונראות העמודות של אותו תפקיד חלים, ונקראות רק העמודות המוצהרות של הארגומנט. הפניה פיזית `source.schema.table`, או כל שם ש-SQL אינו מגיש בו טבלה, נדחית עם HTTP 400 תוך ציון הצורה הנדרשת. ניתן לתת `result_set` גם כשאילתה, שרצה באותו אופן, או כמערך JSON של שורות.

ארגומנט `table_ref` ב-`@command` או ב-`@query` של מקור קוד נקרא על ידי הקוד עצמו. ההפניה שהוא מקבל מחזיקה את שם הטבלה, את העמודות המוצהרות שלה, את `connection` (חיבור PostgreSQL: `host`, `port`, `user`, `password`, `database`, `sslmode`) ואת `sql`, ההצהרה שקוראת את העמודות האלה. הסיסמה היא אסימון שהונפק לקריאה הזו בלבד וקשור לתפקיד הקורא, כך שהטבלה נקראת דרך הצינור המנוהל בתור אותו תפקיד ועמודה שהתפקיד אינו רואה אינה זמינה. החיבור מופנה אל מאזין האסימונים המונפקים, `server.minted_pgwire_port`, שאינו מקבל דבר אחר; זו היציאה היחידה של Provisa שארגז החול של מקור קוד רשאי להגיע אליה, ומארח מרוחק, כמו אשכול Spark, מקבל את הכתובת `server.hostname`. מקור Go מצהיר על השדות האלה ב-struct משלו בשם `TableRef`.

ארגומנט יכול להצהיר על `default`. קריאה בכל משטח רשאית להשמיט את הארגומנט, והוא מקבל את ברירת המחדל; ארגומנט בלי ברירת מחדל הוא חובה, וקריאה שחסר בה נדחית תוך ציון שמו. ברירת המחדל נבדקת מול הסוג של הארגומנט כשהפקודה נשמרת.

```yaml
    arguments:
      - name: config
        type: json
        default: {}
```

פקודה המחזירה קבוצה (מוצהרת דרך `output_columns` ו-`return_schema`) היא
פונקציה מוערכת-טבלה. השתמשו בה בסעיף `FROM` או ב-`JOIN`.

## קריאה לפקודות {: #calling-commands }

הדוגמאות שלהלן משתמשות ב-`label_pets` וב-`random_python_set`, שתי פקודות `python` מהדמו. `random_python_set` מקבלת ארגומנטים פרימיטיביים ומחזירה שורות מפוברקות. `label_pets` מקבלת ארגומנט `result_set` אחד (יחס חיות מחמד) ועוד ארגומנטים סקלריים אופציונליים, ומחזירה עמודות נגזרות.

### 1. ארגומנטים פרימיטיביים בלבד {: #1-primitive-arguments-only }

העבירו ליטרל SQL במקום שבו פקודה מצפה לסקלר. Provisa קוראת אותו כמו ש-PostgreSQL קוראת ליטרל לא מוקלד: בפונקציית הקלט של הפרמטר המוצהר. `random_python_set('10')` קוראת את `'10'` כמספר שלם — ההמרה ש-`SELECT '10'::integer` מבצע. הליטרל `'5.5'` שמועבר לפרמטר `double` הופך לנקודה צפה `5.5`.

```sql
-- random_python_set(rows integer, seed integer)
SELECT * FROM random_python_set('5');
SELECT * FROM random_python_set('5', '42');  -- seed for reproducible output
```

ליטרל שאי אפשר להמיר נכשל עם קוד השגיאה של PostgreSQL:

| SQLSTATE | משמעות | דוגמה |
| --- | --- | --- |
| `22P02` | תחביר קלט לא תקין לסוג | `random_python_set('abc')` ← לא מספר שלם |
| `22003` | ערך מחוץ לטווח הסוג | `random_python_set('99999999999')` ← גדול מדי ל-`integer` |
| `22008` | ערך שדה תאריך/שעה מחוץ לטווח | פקודת תאריך שנקראה עם `'2026-13-01'` |

ערכים שאינם ליטרלים, כמו מחרוזת של Cypher או `TRUE` של SQL, נבדקים כמות שהם מול הסוג המוצהר.

### 2. ארגומנט אחד של ערכת נתונים {: #2-one-dataset-argument }

ארגומנט `result_set` מקבל שלוש צורות, וכולן קוראות רק את העמודות המוצהרות של הארגומנט ומחילות את אבטחת השורות ואת מסכות העמודות של התפקיד הקורא.

Provisa קוראת את היחס כולו, עד תקרת השורות הקשיחה של הקורא. לתפקידים עם הגבלת `max_rows` חלה התקרה הזו; לתפקידים בלי הגבלה חלה מגבלת ברירת המחדל של השרת. יחס שחורג מהתקרה נדחה לפני שהפקודה רצה.

**שם לוגי מוגש.** השם חייב להיות `schema.table` — השם ש-SQL קורא לפיו במודל המוגש. שמות פיזיים בני שלושה חלקים (`source.schema.table`) נדחים.

```sql
SELECT * FROM label_pets('pet_store.pets');
```

**טקסט שאילתה.** כל ביטוי `SELECT`, `WITH` או `VALUES` מתאים. השאילתה רצה דרך אותו צינור מנוהל, בתור התפקיד הקורא. אם לקריאה אין תפקיד קשור, העברת שאילתה נכשלת עם `functions.relation_query_no_role`.

```sql
SELECT * FROM label_pets(
  'SELECT id, name FROM pet_store.pets WHERE available = TRUE'
);
```

**שורות JSON.** העבירו מערך JSON של אובייקטי שורה כשהנתונים כבר בזיכרון או מגיעים ממקור חיצוני.

```sql
SELECT * FROM label_pets(
  '[{"id": 1, "name": "Buddy"}, {"id": 2, "name": "Luna"}]'
);
```

אותן שלוש צורות פועלות ב-GraphQL, pgwire, REST, gRPC, Bolt, Arrow Flight ו-MCP. העבירו את הערך כמחרוזת תחת שם הארגומנט.

ארגומנט `table_ref` פועל אחרת: הוא מקבל רק שם `schema.table`. Provisa מעבירה את השם הזה (בתוספת אסימון שהונפק ופרטי חיבור) לפונקציה הנקראת, שמביאה את הנתונים בעצמה. העברת מחרוזת שאילתה או מערך JSON לארגומנט `table_ref` נכשלת עם `functions.table_ref_not_a_table`.

### הרכבת שאילתה כארגומנט ערכת נתונים {: #composing-a-query-as-a-dataset-argument }

קריאה לפקודה יכולה לשמש גם כערך בצורת שאילתה של ארגומנט `result_set`. השאילתה הפנימית רצה ראשונה; השורות שלה מועברות כ-`result_set` ממומש אל הפקודה החיצונית.

```sql
-- Feed a filtered query result directly into label_pets.
SELECT * FROM label_pets(
  (SELECT id, name FROM pet_store.pets WHERE available = TRUE)
);
```

כל פקודה עוברת את בדיקת חוזה הקלט/פלט שלה. תוצאת השאילתה הפנימית הופכת למילון `{"kind": "result_set", "columns": [...], "rows": [...]}` שהפקודה החיצונית מקבלת כארגומנט `input`.

### 3. כמה ארגומנטים של ערכות נתונים {: #3-multiple-dataset-arguments }

כשפקודה מצהירה על יותר מארגומנט `result_set` אחד, כל אחד מגיע במטען ה-Python תחת שמו. הפונקציה קוראת אותם בנפרד ויכולה לצרף או למזג אותם איך שהיא צריכה.

```python
def match_pets_to_vets(payload, session):
    pets = payload["pets"]     # {"kind": "result_set", "columns": [...], "rows": [...]}
    vets = payload["vets"]

    vet_map = {v["specialty"]: v for v in vets["rows"]}
    result = []
    for row in pets["rows"]:
        vet = vet_map.get(row["species"], {})
        result.append({**row, "vet_name": vet.get("name")})
    return result
```

נרשמת עם שני ארגומנטי `result_set`:

```yaml
arguments:
  - name: pets
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
      - {name: species, type: text}
  - name: vets
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
      - {name: specialty, type: text}
```

קראו לה עם שתי הפניות לטבלאות, אחת לכל ארגומנט:

```sql
SELECT * FROM match_pets_to_vets('pet_store.pets', 'pet_store.vets');
```

ב-GraphQL וב-REST, העבירו כל ארגומנט בשמו:

```json
{ "pets": "pet_store.pets", "vets": "pet_store.vets" }
```

### 4. ערכת נתונים וארגומנטים פרימיטיביים {: #4-a-dataset-plus-primitive-arguments }

ערבבו ארגומנטי `result_set` ו-`column_value` בחופשיות. Provisa מכינה כל ארגומנט מסוג יחס על ידי מימוש או הפניה לטבלה הנקובה, ואז מעבירה סקלרים כפי שהם.

```yaml
arguments:
  - name: input
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
  - name: prefix
    type: text
    default: "P-"
  - name: min_score
    type: integer
    default: 0
```

קריאת ה-SQL מעבירה את הטבלה כארגומנט הראשון ואחריה סקלרים כליטרלים מוקלדים:

```sql
SELECT * FROM label_pets('pet_store.pets', 'PET-', '30');
```

השמיטו ארגומנטים שיש להם ברירת מחדל והם יקבלו את הערכים המוצהרים שלהם:

```sql
SELECT * FROM label_pets('pet_store.pets');  -- prefix = 'P-', min_score = 0
```

### 5. ארגומנט ההפעלה (session) {: #5-the-session-argument }

פקודות Python מקבלות ארגומנט שני לצד המטען: אובייקט session שנושא את הקשר ההפעלה. השתמשו בו כדי לתייג שורות פלט במזהה ה-trace, להסתעף לפי התפקיד הקורא, או לכתוב מידע ביקורת שמצטרף בחזרה ל-trace של ההפעלה.

```python
def label_pets(payload, session):
    rows = []
    for row in payload["input"]["rows"]:
        score_pct = (int(row["id"]) * 37) % 100
        rows.append({
            "id": int(row["id"]),
            "score": round(score_pct / 100.0, 2),
            "label": f"{payload.get('prefix', 'P-')}{row['name']}",
            # Tag each output row with the trace id.
            # Audit rows written during this call carry the same id,
            # so they join back to this invocation in the trace log.
            "trace_id": session.correlation_id,
        })

    # Restrict output for roles without full access.
    if session.role_id not in ("data_steward", "org_admin"):
        rows = [r for r in rows if r["score"] > 0.3]

    return rows
```

לאובייקט ה-session יש ארבעה שדות:

| שדה | סוג | תיאור |
| --- | --- | --- |
| `correlation_id` | `str` | מזהה ה-trace של ההפעלה. שורות ביקורת מצטרפות אליו. |
| `identity` | `str` | `"definer"` או `"invoker"` — באיזו זהות הקריאה רצה. |
| `role_id` | `str \| None` | מזהה התפקיד הקורא. |
| `token` | `str` | אסימון קצר-חיים להפעלת pgwire שהונפקה. |

ה-session הוא לקריאה בלבד. אי אפשר לשנות את התפקיד או את האסימון שלו מתוך הפקודה.

## חוזה ערכת הנתונים {: #the-dataset-contract }

כל ארגומנט `table_ref` או `result_set` רשאי להצהיר על **חוזה עמודות קלט**: רשימה מסודרת
של עמודות מוקלדות-IR ב-`FunctionArgument.columns`. הפקודה עצמה מצהירה על
**חוזה עמודות פלט** ב-`Function.output_columns`.

שני החוזים מאומתים fail-loud בכל הפעלה:

- **קלט (result_set בלבד):** לאחר המטריאליזציה, Provisa מאמתת את השורות מול
  העמודות המוצהרות. שדות עודפים, שדות חסרים וסוגים שגויים — כולם מעלים HTTP 422.

- **פלט:** שורות המוחזרות על ידי הפקודה מאומתות מול `output_columns` לפני שהן
  מגיעות לקורא.
- **הטלה צרה:** כשחוזה קלט מוצהר, קריאת הטבלה מטילה
  **רק את העמודות ההן** (`SELECT "pets"."id", "pets"."name" FROM "pet_store"."pets"`)
  במקום `SELECT *`.

### אוצר מילות הסוגים של IR {: #the-ir-type-vocabulary }

סוגי העמודות בחוזים משתמשים בשמות הטיפוסים הקנוניים של ה-IR:

`smallint` `integer` `bigint` `text` `boolean` `float` `double` `numeric`
`date` `timestamp` `time` `uuid` `bytea` `json`

כינויים נפוצים מתפענחים אוטומטית (`varchar` → `text`, `int4` → `integer`, `jsonb` → `json`,
וכן הלאה).

`return_schema` הוא **ההטלה ל-GraphQL** של `output_columns`. מקור האמת הוא `output_columns`, לכן הצהירו עליו לאימות ול-lineage, והוסיפו `return_schema` ליצירת טיפוסי GraphQL.

## כתיבת פקודה {: #authoring-a-command }

### קובץ תצורה {: #config-file }

הדוגמה הזו היא פקודת `python`, ולכן היא נטענת רק היכן שקוד מארח מותר (ראו [קוד מארח](#host-code)).

```yaml
functions:
  - name: label_pets
    description: Label pets with a prefix and score threshold
    domain_id: pet-store
    kind: query
    impl_kind: python
    source_id: ""
    function_name: label_pets
    returns: ""
    binding:
      callable: demo.py_functions:label_pets
    arguments:
      - name: input
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}   # narrow input contract
          - {name: name, type: text}
      - name: prefix
        type: text
        default: "P-"
      - name: min_score
        type: integer
        default: 0
    visible_to: [data_steward]
    output_columns:
      - {name: id, type: integer}
      - {name: score, type: double}
      - {name: label, type: text}
    return_schema:
      type: array
      items:
        type: object
        properties:
          id: {type: integer}
          score: {type: number}
          label: {type: string}
```

הווריאנט של gRPC ‏(`enrich_grpc_set`) עוקב אחר אותה תבנית אך מציין `impl_kind: grpc`
ו-`binding` עם המפתחות `target` ו-`method` במקום `callable`:

```yaml
  - name: enrich_grpc_set
    impl_kind: grpc
    binding:
      target: ${env:DEMO_GRPC_TARGET:-localhost:50071}
      method: /provisa.demo.Enrich/EnrichRows
    arguments:
      - name: input
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}
          - {name: region, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: embedding, type: text}
      - {name: geo, type: text}
```

### מה פקודה אומרת על עצמה {: #command-hints }

מי שקורא לפקודה רוצה לעיתים קרובות לדעת מה טיבה לפני שהוא קורא לה, במיוחד כשהקורא הוא מודל AI. אפשר להצהיר על ארבעה דברים, כל אחד `true` או `false`:

| רמז | משמעות כשהוא נכון |
|---|---|
| `deterministic` | אותו קלט נותן אותה תשובה |
| `idempotent` | קריאה כפולה לא עושה יותר מקריאה אחת |
| `reversible` | אפשר לבטל את מה שהיא משנה |
| `reaches_outside` | היא קוראת לשירות ש-Provisa לא מפעילה |

```yaml
functions:
  - name: label_pets
    hints:
      deterministic: true
      reaches_outside: false
```

רמז שהושמט נקרא כלא מוצהר. רמזים רק מיידעים את הקורא. שום זכות או אישור לא תלויים בהם. לקוחות MCP מקבלים את `idempotent`, `reversible` ו-`reaches_outside` כהערות כלי. ב-SQL כל הארבעה הם עמודות של `meta.tracked_functions` ו-`meta.tracked_webhooks`.

[סוכן](define-an-agent.md) שקוראים לו כפקודה לעולם לא מצהיר על `deterministic`. Provisa מסיקה זאת מהצעדים של הסוכן.

Provisa מוסיפה את מה שהיא יכולה לראות בעצמה. היא יודעת אם הפקודה כותבת ואם נעשה בה שימוש במודל, וקריאות קודמות נותנות את הזמן והעלות הרגילים. אתם רואים את שני הסוגים יחד בדף Commands.

### ממשק הניהול {: #admin-ui }

טופס הפקודה ב-**Settings ← Commands** כולל עורך עמודות-קלט לכל ערכת נתונים (שורה אחת
לכל עמודה מוצהרת, עם בורר סוג IR) ועורך עמודות-פלט. שמרו את הטופס כדי
לרשום או לעדכן את הפקודה ללא טעינת תצורה מחדש.

## הרכבה מוטבעת {: #inline-composition }

פקודות יכולות להופיע **בתוך** משפט SQL גדול יותר, שבו אתם מצרפים אותן, משתמשים בהן בתת-שאילתה או מטילים אותן; `SELECT * FROM fn(args)` הוא רק הצורה הפשוטה ביותר. היוצא מן הכלל הוא פעולת כתיבה של מקור מרוחק, כי קוראים לה לבדה (ראו [מדוע אי אפשר להרכיב אותה](#why-it-cannot-be-composed)).

```sql
-- Label pets inline and join the result back to the source table.
SELECT p.id, p.name, lp.score, lp.label
FROM   pet_store.pets p
JOIN   label_pets('pet_store.pets') lp ON p.id = lp.id
WHERE  lp.score > 0.8;
```

לפני שממשל, אימות או ניתוב רצים, הצינור מזהה קריאות לפקודות רשומות,
מבצע כל אחת דרך המבצע הממושל המשותף (כך שחוזה הקלט/פלט ומודל הזהות חלים
בדיוק כמו בקריאה ישירה), וכותב מחדש את אתר הקריאה ליחס מקומי מוקלד.

ההצבה מסתגלת לגודל: עד 1,000 שורות התוצאה מוטבעת כרשימת `VALUES` מוקלדת;
מעל לסף הזה היא נרשמת כיחס מקומי בעל שם במנוע.

משפט שעבר לוקליזציה מנותב כרגיל. שאילתות חד-מקוריות נשארות על המקור; רק שאילתות
חוצות-מקורות באמת הולכות למנוע הפדרציה.

## פעולת כתיבה של מקור מרוחק {: #a-remote-sources-write-operation }

מקור OpenAPI, GraphQL מרוחק או gRPC מציע פעולות כתיבה. רישום אחת מהן כפקודה הופך אותה לניתנת לקריאה, מנוהלת ומבוקרת מכל משטח. הוספת המקור אינה רושמת אף אחת מהן; אתם רושמים את הרצויות, אחת אחת, כפי שאתם רושמים טבלאות.

מה מקור מציע:

| סוג מקור | פעולות מוצעות | שם הפעולה |
| --- | --- | --- |
| `openapi` | כל פעולה שאינה GET במפרט | ה-`operationId` |
| `graphql_remote` | כל שדה מסוג `Mutation` המרוחק | שם השדה |
| `grpc_remote` | כל מתודה המסווגת כ-mutation | `Service.Method` |

### רישום אחת {: #register-one }

1. פתחו את **מודל → פקודות** והוסיפו פקודה.
2. בחרו את המקור המרוחק. הטופס עובר לבורר פעולות המפרט מה שהמקור מציע.
3. בחרו את הפעולה, תחום ואת התפקידים שרשאים לקרוא לה.
4. אפשר להפעיל את **דורש אישור** ולמלא את השדה **כותב לטבלה**.

דרך ה-API של GraphQL לניהול, `availableFunctions(sourceId, schemaName)` מפרט את הפעולות. שם הסכמה הוא `openapi`, `graphql` או `grpc_remote`, לפי סוג המקור.

כל השאר נגזר מהפעולה, לא משנה מה הטופס שולח. Provisa דורס את השדות האלה:

```python
body.implKind = "source_operation"
body.kind = "mutation"
body.schemaName = OPERATION_SCHEMA[source_type]
body.returns = ""
body.binding = {}
body.materialize = False
body.arguments = [{"name": a, "type": "json"} for a in operation.arguments]
```

כל ארגומנט מוגדר כ-`json`. הארגומנטים של הפעולה הם פרמטרי הנתיב שלה ב-OpenAPI (ועוד `body` כשהפעולה מקבלת גוף בקשה), ארגומנטי ה-mutation שלה ב-GraphQL או שדות הבקשה שלה ב-gRPC. פעולה שהמקור אינו מציע נדחית ב-422, `functions.operation_not_offered`.

### קריאה לפעולה {: #calling-it }

Provisa אינו מעצב, מגדיר סוג או בודק את הקלט. כל ארגומנט עובר לשירות המרוחק ללא שינוי, עם האישור של המקור, והתשובה של השירות המרוחק חוזרת ללא שינוי. Provisa שולט במי רשאי לקרוא, באיזה תחום, האם נדרש אישור, ורושם את הקריאה.

כך השירות המרוחק מקבל את הארגומנטים:

- **OpenAPI.** פרמטרי נתיב ממלאים את תבנית הנתיב. `body` הוא גוף הבקשה ב-JSON. כל ארגומנט אחר עובר במחרוזת השאילתה.
- **GraphQL.** ארגומנטים נשלחים כמשתנים מוגדרי סוג, כל אחד מוצהר עם הסוג שהסכמה המרוחקת נותנת לו. ה-mutation מבקש בחזרה את שדות הסקלר וה-enum של התשובה, ואת אלה של אובייקטים שבתוכה עד שתי רמות עומק.
- **gRPC.** הארגומנטים הופכים להודעת הבקשה של `Service.Method`.

התשובה היא שורות הפקודה: אובייקט הוא שורה אחת, רשימת אובייקטים היא השורות שלה, וכל דבר אחר הוא שורה אחת `{"result": ...}`.

ב-GraphQL הפקודה היא שדה mutation והתשובה שלה היא הסקלר JSON.

```graphql
mutation {
  createIssue(input: {repositoryId: "R_kgDO...", title: "Crash on save"})
}
```

במשטחי ה-SQL (pgwire ואחרים שמעבירים SQL) כתבו כל ארגומנט כליטרל JSON בתוך מחרוזת. `'{"title": "x"}'` הוא אובייקט, `'"text"'` מחרוזת, `'3'` מספר. ליטרל שאינו JSON תקין נכשל ב-422, `functions.json_argument_invalid`.

```sql
SELECT * FROM create_issue('{"repositoryId": "R_kgDO...", "title": "Crash on save"}');
```

ב-REST שלחו ב-POST אובייקט JSON של ארגומנטים אל `/data/rest/{domain}/commands/{command}`. ארגומנט `json` מתועד במפרט שנוצר כערך כלשהו.

```bash
curl -X POST https://acme.provisa.org/data/rest/engineering/commands/create_issue \
  -H "Content-Type: application/json" \
  -d '{"input": {"repositoryId": "R_kgDO...", "title": "Crash on save"}}'
```

### דחיות {: #refusals }

הדחייה של השירות המרוחק חוזרת כפי שהשירות ניסח אותה.

| השירות המרוחק | Provisa משיב |
| --- | --- |
| דוחה את הקריאה (HTTP 4xx, `errors` של GraphQL, קריאת gRPC שנדחתה) | 422, `functions.remote_refused`, עם `remote_status` ו-`answer` |
| נכשל (HTTP 5xx) | 502, `functions.remote_refused` |

האם האישור של המקור רשאי לבצע את הפעולה נתון להכרעת השירות המרוחק, כשקוראים לפעולה. Provisa אינו יכול לנסות כתיבה ברישום בלי לבצע אותה.

### אישור {: #approval }

הפעילו **דורש אישור** וכל קריאה מוצגת ל-hook האישור של הפריסה לפני שהיא רצה. היא רצה רק אם ה-hook מאשר.

- לא הוגדר hook: 403, `functions.approval_unavailable`.
- ה-hook דוחה: 403, `functions.approval_denied`, עם הנימוק של ה-hook.

ה-hook מקבל את הקורא, התפקיד, שם הפקודה והארגומנטים שלה. ראו [Hook אישור ABAC](security.md#abac-approval-hook). הדגל נשמר כ-`Function.requires_approval`, והבדיקה חלה על כל פקודה שמגדירה אותו.

### כותב לטבלה {: #writes-table }

ציינו בשדה **כותב לטבלה** את הטבלה שהפעולה כותבת אליה, בצורת `schema.table`. היא חייבת להיות טבלה רשומה של המקור של הפקודה עצמה, אחרת השמירה נדחית ב-422, `actions.written_table_not_registered`. ההגדרה אופציונלית.

אחרי כל קריאה שהשירות המרוחק מקבל, Provisa מתייחס אליה ככתיבה לטבלה זו. הוא משליך את התשובות השמורות במטמון של הטבלה, מסמן כמיושנות את התצוגות הממומשות שמעליה, פולט את אירוע השינוי, מריץ את הפקודות שרצות כשהיא משתנה וטוען מחדש את הטבלה כשהיא מוחזקת במצב hot.

כאשר הטבלה נקראת מההעתק המלא שלה (הגדרות המפעיל מציבות אותה שם, או שהמנוע אינו יכול לקרוא את המקור שלה במקומו), לאחר הקריאה מתבקשת בנייה של ההעתק, עם הסיבה `write`. הקוראים שומרים על ההעתק הישן עד שהחדש מחליף אותו. לטבלה המשוכפלת שורה אחר שורה, או לטבלה עם עמודת פרמטר, אין העתק מלא לבנות מחדש.

### מדוע אי אפשר להרכיב אותה {: #why-it-cannot-be-composed }

פעולת כתיבה היא פעולה. היא לא ממירה נתונים, ו-view או view ממומש שהיו מכילים אחת היו מבצעים את הכתיבה בכל קריאה או רענון. לכן הקריאה עומדת לבדה. `SELECT * FROM create_issue(...)` לבדו מריץ אותה, ואותה קריאה בתוך משפט גדול יותר נדחית בכל מקום שבו היא נמצאת, בצירוף, בתת-שאילתה או בהטלה.

תצוגה או תצוגה ממומשת שהגדרתה קוראת לאחת כזו נדחית בעת שמירתה. הגדרה שאינה ניתנת לניתוח נדחית אף היא כל עוד רשומה פעולת כתיבה כלשהי, כי אי אפשר להראות שאינה קוראת לאף אחת.

```text
command 'create_issue' writes to its source and is called on its own: it cannot be composed in a query, a view or a materialized view
```

גם פעולת מקור אינה צומת lineage. ה-lineage נקרא מה-SQL של views ושאילתות, שבו פקודה מופיעה כצומת, ואף הגדרה שמורה לא יכולה לקרוא לפעולת מקור.

## SQL טבעי על מקור רלציוני {: #native-sql-on-a-relational-source }

פקודת `source_query` על מקור רלציוני מחזיקה SQL שנכתב בניב של המקור עצמו. היא רצה ישירות על המקור, מעל החיבור ש-Provisa כבר מחזיקה עבורו. מנוע הפדרציה לעולם אינו רואה את הטקסט, וכך גם השכבה הסמנטית. השתמשו בה כשהעבודה שייכת ל-SQL של המקור עצמו, כמו כתיבה רב-שלבית או הרחבה של ספק.

ה-binding מחזיק את הטקסט כ-`sql`. הוא יכול להיות הצהרה אחת או כמה, מופרדות בנקודה-פסיק:

```yaml
functions:
  - name: add_pair
    source_id: sales-pg
    function_name: add_pair
    returns: ""
    kind: mutation
    impl_kind: source_query
    domain_id: sales
    visible_to: [writer]
    writes_table: public.orders
    arguments:
      - {name: a, type: integer}
      - {name: b, type: integer}
      - {name: r, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: region, type: text}
    binding:
      sql: |
        INSERT INTO public.orders (id, region) VALUES ({{a}}, {{r}});
        INSERT INTO public.orders (id, region) VALUES ({{b}}, {{r}});
        SELECT id, region FROM public.orders WHERE id IN ({{a}}, {{b}}) ORDER BY id
```

בממשק הניהול, בחרו **Native SQL (relational source)** כמימוש, ואז את המקור ואת ה-SQL.

### ארגומנטים {: #arguments }

כתבו ארגומנט כ-`{{name}}`, כמו בפקודת pipeline ובפקודת הצהרה. כל קריאה ממירה את הערך לסוג המוצהר של הארגומנט ושולחת אותו למסד הנתונים כפרמטר קשור (bound). ערך לעולם אינו נכתב לתוך טקסט ה-SQL, ולכן `it's; DROP TABLE public.orders; --` נשמר כמחרוזת הזו. אפשר להשתמש בארגומנט כמה פעמים שרוצים; כל הופעה קושרת את אותו ערך.

### טרנזקציה אחת {: #one-transaction }

ההצהרות רצות לפי הסדר, בטרנזקציה אחת על המקור. אם הצהרה כלשהי נכשלת, אף אחת לא מבצעת commit. כשכולן מצליחות, כולן מבצעות commit. הקריאה עונה בשורות של ההצהרה האחרונה, הנבדקות מול עמודות הפלט המוצהרות של הפקודה כמו בכל פקודה. פקודה שאינה מצהירה על עמודות פלט (`output_columns: []`) אינה עונה דבר.

הפקודה פותחת ומבצעת commit לטרנזקציה משלה. `BEGIN` או `COMMIT` שלקוח שולח סביב הקריאה אינם עושים דבר, כמו בכל פקודה. קריאה אחת מגיעה למקור אחד.

### סוג וטבלה שנכתבת {: #kind-and-written-table }

Provisa אינה מנתחת SQL טבעי כדי להחליט מה הוא עושה. הפקודה היא שאילתה או מוטציה כי אתם מצהירים כך, והטבלה שהיא כותבת היא זו שנקבה ב-`writes_table`. אחרי קריאה לפקודה שנוקבת באחת, Provisa מתייחסת לקריאה ככתיבה לאותה טבלה, כפי שהיא עושה עבור [פעולת כתיבה של מקור מרוחק](#writes-table). התגובות השמורות של הטבלה נמחקות והתצוגות הממומשות שמעליה מסומנות כמיושנות.

### שאילתה קוראת ומוטציה כותבת {: #a-query-reads-and-a-mutation-writes }

פקודה שהוצהרה כשאילתה רצה בטרנזקציה לקריאה בלבד, כך שמסד הנתונים עצמו מונע ממנה לכתוב. אם הטקסט שלה מחזיק `INSERT`, `UPDATE`, `DELETE` או כל כתיבה אחרת, PostgreSQL דוחה אותה עם `read_only_sql_transaction` (SQLSTATE 25006). הקריאה נכשלת עם השגיאה הזו ושום דבר אינו מבוצע ב-commit. הגדרת הקריאה בלבד מסתיימת עם הטרנזקציה, ולכן הקריאה הבאה על אותו חיבור מתחילה בקריאה-כתיבה. פקודה שהוצהרה כמוטציה רצה בקריאה-כתיבה.

### פקודה כותבת נקראת לבדה {: #a-writing-command-is-called-on-its-own }

פקודת SQL טבעי שהוצהרה כמוטציה אינה יכולה להיות מורכבת בהצהרת SQL גדולה יותר, כמו צירוף או תת-שאילתה, או בהגדרה של view או של תצוגה ממומשת. היא הייתה כותבת בכל פעם שההצהרה נקראת או שהתצוגה מתרעננת, ולכן Provisa דוחה את ההצהרה או את ההגדרה ונוקבת בפקודה. קראו לה לבדה, כמו ב-`SELECT * FROM add_pair(10, 11, 'north')`. פקודת SQL טבעי שהוצהרה כשאילתה עדיין ניתנת להרכבה.

### ממשל {: #governance }

הקריאה מנוהלת כמו קריאה לפרוצדורה מאוחסנת. התפקיד חייב להחזיק `command_execution`, להיות מוקצה לפקודה ולהגיע לתחום שלה. כש-**Requires approval** מופעל, ה-hook של האישור בפריסה מחליט על כל קריאה. Provisa אינה בודקת את ההצהרות אחת אחת.

### מה נדחה כשהיא נשמרת {: #what-is-refused-when-you-save-it }

הטקסט מפוצל להצהרות על ידי ה-tokenizer של ניב המקור עצמו. נקודה-פסיק בתוך מחרוזת במרכאות, גוף ב-dollar-quote או הערה אינה מסיימת הצהרה. פקודה נדחית עם 422, `actions.native_sql_invalid`, כאשר:

| הטקסט | הסיבה |
| --- | --- |
| נוקב ב-`{{x}}` והפקודה אינה מצהירה על ארגומנט `x` | כל שם חייב להיות ארגומנט |
| אינו נוקב לעולם בארגומנט מוצהר | כל ארגומנט חייב להיות בשימוש |
| מחזיק `{{x}}` בתוך מחרוזת במרכאות | אפשר היה למלא אותו רק על ידי כתיבת הערך לתוך הטקסט |
| מחזיק פרמטר דרייבר כמו `$1` | כתבו את הארגומנט כ-`{{name}}` |
| יש בו הצהרה שמתחילה ב-`BEGIN`, `START`, `COMMIT`, `ROLLBACK`, `END` או `ABORT` | הפקודה מריצה טרנזקציה משלה |
| ה-tokenizer אינו יכול לקרוא אותו, כמו מחרוזת שלא נסגרה | אי אפשר לפצל אותו להצהרות |
| נמצא על מקור שאינו רלציוני | SQL טבעי רץ על מקור רלציוני |
| נמצא על סוג מקור רלציוני ש-SQL טבעי עדיין אינו רץ עליו | ההודעה נוקבת בסוג |

פקודות SQL טבעי רצות על מקורות PostgreSQL.

## פקודות ו-Data Lineage {: #commands-and-lineage }

משום שכל פקודה מצהירה על עמודות הקלט והפלט שלה, Data Lineage ברמת העמודה **נסגר על פני
גבול הפקודה האטום**. מנוע ה-Data Lineage מיישם סגור זיהום: כל עמודת פלט מוצהרת
נגזרת מכל עמודת קלט מוצהרת.

רוחב חוזה הקלט שלכם קובע את הדיוק של הסגירה הזו. קלט צר, שמחזיק רק את העמודות שהפקודה צריכה, יוצר חרוט lineage הדוק וקריא. הצהרה על כל עמודה של יחס המקור מתפזרת לרוחב על כל פלט. זה עדיין תקין, כי שום lineage לא אובד, אבל זה מטשטש את יכולת המעקב.

ככלל אצבע, העבירו את ההטלה המינימלית שהפקודה צריכה, והחזירו רק עמודות נגזרות. קלטים שמוחזרים כמו שהם מרחיבים את חרוט הזיהום, לכן השמיטו אותם.

ראו [Data Lineage](lineage.md) לאופן שבו צמתי פקודה מופיעים ב-DAG וכיצד לקרוא אותם.

## רשימת היתר ליציאה {: #egress-allowlist }

פקודות `http` ו-`grpc` קוראות לנקודות קצה חיצוניות. כל מארח יעד חייב להופיע ב-`udf_egress_allowlist` של הפריסה. Loopback (`localhost`, `127.0.0.1`, `::1`) מותר תמיד. בלי רשימת היתרים, כל יציאה חיצונית נדחית עם HTTP 403, ואין ברירת מחדל שקטה.

## קוד מארח {: #host-code }

פקודת `python` קוראת ל-`module:attr` בתוך התהליך של השרת, ופקודת `script` מריצה תת-תהליך על המארח של השרת. כל אחת מהן רצה עם כל מה שהשרת יכול להגיע אליו: הזיכרון שלו, האישורים שלו, הקבצים שלו והרשת שלו. קוד זדוני, פגום או זללני יכול לקרוא כל דבר מאלה, להרעיב את השרת או להפיל אותו. רשומת הפקודה במודל מחזיקה רק הפניה לקוד (`module:attr`, או הנתיב של הסקריפט), ולכן הקוד עצמו אינו עובר עם המודל כשהמודל מקודם לסביבה אחרת.

הגדרת הפריסה `commands.allow_host_code` שולטת בשני הסוגים. כברירת מחדל היא כבויה. כל עוד היא כבויה:

- רישום פקודה מאחד משני הסוגים נדחה, בין דרך ה-API של הניהול ובין מקובץ תצורה;
- עדכון פקודה לאחד משני הסוגים נדחה;
- קריאה לפקודה קיימת מאחד משני הסוגים נדחית, עם HTTP 403 והקוד
  `functions.host_code_refused`.

רק המפעיל יכול לקבוע את ההגדרה. היא נמצאת בדף הגדרות הפריסה תחת אבטחה, ואפשר לקבוע אותה גם בקובץ התצורה או בסביבה:

```yaml
server:
  commands:
    allow_host_code: true
```

```bash
PROVISA_COMMANDS_ALLOW_HOST_CODE=true
```

[מקורות קוד](code-sources.md) הם החלופה המנוהלת: הקוד שלהם רץ בארגז חול, מוצמד לגרסה ומקודם יחד עם המודל.

### ארגז חול של מקור קוד לעומת python בתוך התהליך {: #code-source-sandbox-vs-python-in-process }

worker של מקור קוד רץ תחת ארגז החול של תהליכי מערכת ההפעלה. ב-macOS, `sandbox-exec` מחיל פרופיל deny-all שמתיר רק קריאות מתיקיות מוצהרות וגישת רשת דרך ה-proxy של היציאה. ב-Linux, Landlock מגביל את הגישה למערכת הקבצים ומסנן seccomp חוסם יצירת sockets חדשים מלבד TCP. בכל מקרה, worker אינו יכול לקרוא קבצים שרירותיים, לכתוב למערכת הקבצים או לפנות לכתובת מחוץ לרשימת ההיתר של ה-proxy של היציאה.

פקודת `python` ‏(`impl_kind: python`) פועלת אחרת. היא רצה בתוך התהליך של השרת — בלי worker ובלי ארגז חול. יש לה אותה גישה כמו לתהליך השרת עצמו. השתמשו בפקודות `python` רק כשאתם שולטים ב-callable ובוטחים בו. מקורות קוד הם הבחירה הנכונה לקוד שסיפק משתמש או לכל קוד שאתם רוצים בארגז חול, מוצמד לגרסה ומקודם יחד עם המודל.

## מעקב הפעלות {: #invocation-tracing }

כל הפעלה פולטת trace, יהיה התוצאה אשר תהיה. ה-trace מכיל את שם הפקודה, סוג התעבורה, מודל הזהות (DEFINER או INVOKER), הפניות ליחסי הקלט, מזהה התפקיד וקרדינליות הפלט. ה-dispatcher פולט אותו, ולכן אף `impl_kind` לא יכול לדלג עליו.

## פתיחה בסיירים {: #opening-in-the-explorers }

כשאתם עוקבים אחר קישור Cypher או SPARQL של פקודה מדף Commands או מרשימת הפקודות של טבלה, השאילתה רצה מיד. אתם רואים תוצאות מיד בלי שלב Run נוסף.

פקודת מוטציה נפתחת בסייר Cypher בלי לרוץ. הסייר מחזיק אותה בלי להריץ כי הרצה מיידית הייתה מבצעת את הכתיבה. מלאו את הפרמטרים, ואז הריצו אותה במכוון.

## הצהרות של מקור קוד {: #code-source-declarations }

הייצוא של מקור קוד הופך לפקודות ולטבלאות דרך תגיות בהערות התיעוד שלהם. ייצוא שמתויג `@command` הוא מוטציה; `@query` הוא קריאה.

ב-Node.js, התגיות הן שורות הערת JSDoc מעל הפונקציה:

```typescript
/**
 * @command Refund an order.
 * @param order_id - The order to refund.
 */
export async function refundOrder(inputs: { order_id: number }): Promise<{ ok: boolean }> {
  // ...
}

/**
 * @query Score orders for a region.
 */
export function scoreOrders(
  inputs: { factor: number },
  orders: TableRef<{ id: number; region: string }>
): Array<{ id: number; score: number }> {
  // ...
}
```

ב-Python, Go ו-Rust, התגיות הן שורות בתוך ה-docstring או הערת התיעוד:

```python
def label_pets(payload, session):
    """@query Label pets with a prefix and score."""
    ...

def refund_order(payload, session):
    """@command Refund an order and return the updated row."""
    ...
```

תגית לא מוכרת היא שגיאה בזמן קריאת החבילה. המקור נדחה וכל תגית לא מוכרת מפורטת בשמה. תגיות JSDoc סטנדרטיות (`@param`, `@returns` וכן הלאה) מתקבלות לצד אלה של Provisa במקורות Node.js; Python, Go ו-Rust מקבלים רק את התגיות של Provisa.

התיאור שאתם כותבים ב-docstring או בהערת ה-JSDoc הופך לתיאור הפקודה בממשק ובתיעוד ה-API שנוצר.

## CLI: provisa metadata export

`provisa metadata export` הוא משימה בשכבת ה-shell ורץ מחוץ לנתיב ה-RPC הממושל. הוא מפעיל את פרסום המטא-דאטה לפי דרישה של השרת הפועל בשליחה אל `/admin/syncing/publish`, הפרסום ש-**Publish now** בדף Context Sync מריץ, לכל רשומה שהכיוון שלה כולל Export.

השתמשו בה כדי להניע ייצואים מתוזמנים מ-cron או מ-CI כשלוח הזמנים המוגדר ב-`reconcile_cron`
אינו גרעיני מספיק:

```bash
provisa metadata export --api https://acme.provisa.org --token "$PROVISA_API_TOKEN"
```

יציאה 0 = פרסום מלא. יציאה 1 = פרסום חלקי או כשל בחיבור.

למדריך הדגלים המלא, אפשרויות האימות, מתן שמות מארחים בריבוי-דיירים ודוגמת cron, ראו
[ייצוא מטא-דאטה: משורת הפקודה](metadata-export.md#from-the-command-line).

פקודות מופיעות בהטלת ה-git של כל סביבה. ראו [סביבות](environments.md) לאופן שבו פקודה והקצאות התגיות שלה שורדות מיזוג ומשיכה.

## יצירת command bindings לספרייה שכבר אתם משתמשים בה {: #creating-command-bindings-for-a-library-you-already-use }

### מהו command binding {: #what-a-command-binding-is }

command binding הוא השם שבו פקודה או פונקציה משתמשת בשפה מסוימת. כל פקודה מקבלת binding ברירת מחדל שנוצר בכל משטח ש-Provisa חושפת: SQL, Cypher, GraphQL, REST, MCP, SPARQL ואחרים. שינוי שם של binding בשפה אחת, או החרגת הפקודה משפה לחלוטין, הם הצהרה מפורשת. השמיטו שפה מההצהרה והפקודה תופיע שם בשם שנוצר לה.

SPARQL קורא לפקודה דרך פסוקית `SERVICE` שנוקבת בקישור ה-SPARQL שלה:

```sparql
SELECT ?step ?label ?key ?relationship WHERE {
  SERVICE <urn:provisa:command:provisa.shortest_path> {
    [] provisa:start_label "Customers" ; provisa:start_key "1" ;
       provisa:end_label "Products" ; provisa:end_key "7"
  }
} ORDER BY ?step
```

כל טריפלט נותן לארגומנט אחד ערך ליטרלי, ואפשר להשמיט ארגומנט שיש לו ברירת מחדל. כל עמודת פלט שהפקודה מצהירה עליה קושרת את המשתנה ששמו כשמה, ו-null משאיר את המשתנה הזה לא קשור. פקודה שמשנה נתונים, או שאינה מצהירה על עמודות פלט, נדחית, וכך גם כל שירות אחר.

SQL היא השפה היחידה שאי אפשר להחריג. כל משטח אחר מתקמפל ל-SQL, ולכן פקודה שהופנתה רק ל-Cypher עדיין יש לה binding ב-SQL.

וריאנט שמחזיר צורת תוצאה אחרת הוא פקודה בפני עצמה. כש-`apoc.text.join` של APOC מחזיר מחרוזת פשוטה אבל פקודת `text_join` הכללית שלכם מחזירה ערכת שורות, אלה שתי פקודות עם שני מימושים. הפקת תוצאות בצורה שהקורא מצפה לה היא באחריות מפתח הפקודה. command binding הוא שם. ארגומנטים, ממשל והרשאות מוצהרים פעם אחת על הפקודה, וכל ה-bindings חולקים אותם.

מונח אחד שיש להפריד: term binding מצמיד מונח אונטולוגיה לעמודה, ונראה בלשונית **Bound columns** של העמודה. זה מנגנון אחר. כתבו תמיד "command binding" במלואו.

### תבנית לתוצאה {: #a-template-for-the-result }

קישור ה-MCP של פקודה יכול לנקוב בתבנית: קובץ HTML שבו מוצגת תוצאת הפקודה, עם עמודות הפלט שהוא צריך. קבעו אותה בלשונית Bindings של הפקודה, או בקובץ התצורה:

```yaml
functions:
  - name: change_map
    # ...
    output_columns:
      - {name: initiative, type: text}
      - {name: group, type: text}
      - {name: severity, type: integer}
    language_bindings:
      mcp:
        template:
          name: change_map.html
          columns: [initiative, group, severity]
          html: |
            <ul id="map"></ul>
            <script>
              window.addEventListener("message", (event) => {
                if (event.data.method !== "ui/notifications/tool-result") return;
                for (const row of event.data.params.structuredContent.rows) {
                  const item = document.createElement("li");
                  item.textContent = `${row.initiative}: ${row.severity}`;
                  document.getElementById("map").append(item);
                }
              });
            </script>
```

השמירה נדחית, תוך ציון העמודה, כשהפקודה לא מחזירה עמודה שהתבנית צריכה. עמודה עם כינוי מתבקשת לפי הכינוי שלה, השם שהשורות נושאות.

לקוח שתומך ב-MCP Apps פותח את התבנית עם השורות שהקורא רשאי לקרוא, וכך גם הצ'אט של Provisa. כל לקוח מקבל את השורות האלה גם כטבלה בתשובת הכלי. פקודה עם תבנית מופיעה ככלי גם ברשימת הכלים הקצרה וגם במלאה.

התבנית מציגה את מה שהפקודה החזירה. הסקריפטים והסגנונות שלה חייבים להיות בתוך הקובץ: הדף מוגש עם מדיניות תוכן שחוסמת כל כתובת חיצונית, ובקשה שהוא שולח ללקוח נדחית.

### כמה עבודה זה? {: #how-much-work-is-it }

זה תלוי במקום שבו הספרייה רצה.

| ספרייה | סוג פקודה | מאמץ |
| --- | --- | --- |
| ביטוי סקלרי טהור ב-SQL | תבנית ביטוי SQL | דקות |
| ספריית Python | פקודת `python` | קטן |
| כל דבר שניתן לקרוא לו משורת הפקודה | פקודת `script` | קטן |
| שירות קיים בשפה אחרת | פקודת `http` או `grpc` | בינוני; אתם מריצים את השירות |
| תוסף הקשור ל-runtime אחר (למשל הרחבת Neo4j ב-Java) | רשמו את המערכת הזו כמקור של Provisa ושאלו אותה במקומה | תלוי |

דוגמה אחת לכל שורה.

**תבנית ביטוי SQL.** `apoc.text.join(list, sep)` של APOC מצרף רשימה למחרוזת. המקבילה ב-SQL היא `array_to_string`. הצהירו עליה כפונקציה עם תבנית ביטוי SQL, תנו ל-command binding של Cypher את שם ה-APOC שלה, והניחו ל-transpiler לטפל ביתר:

```yaml
functions:
  - name: text_join
    kind: query
    impl_kind: sql_expression
    binding:
      sql: "array_to_string({list}, {sep})"
    arguments:
      - name: list
        type: String
      - name: sep
        type: String
    language_bindings:
      cypher:
        name: apoc.text.join
```

ה-transpiler כותב מחדש את `{list}` ו-`{sep}` לניב של כל מנוע כשהפונקציה נשמרת. תבנית שבורה נכשלת כששומרים אותה.

**ספריית Python.** נניח שאתם רוצים ש-`langdetect` תהיה נגישה כפונקציה מנוהלת. הפנו פקודת `python` ל-callable בבסיס הקוד שלכם:

```yaml
functions:
  - name: detect_language
    kind: query
    impl_kind: python
    binding:
      callable: myapp.text_functions:detect_language
    arguments:
      - name: text
        type: String
    output_columns:
      - {name: language, type: text}
      - {name: confidence, type: double}
```

פקודות `python` רצות בתוך התהליך על מארח השרת. המפעיל חייב להפעיל קוד מארח תחילה (ראו [קוד מארח](#host-code)).

**פקודת script.** `pdfinfo` הוא כלי שורת פקודה. פקודת `script` עוטפת אותו:

```yaml
functions:
  - name: pdf_info
    kind: query
    impl_kind: script
    binding:
      argv: ["pdfinfo", "/mnt/files/{file_path}"]
    arguments:
      - name: file_path
        type: String
    output_columns:
      - {name: pages, type: integer}
      - {name: title, type: text}
```

כמו `python`, פקודות `script` דורשות את הגדרת המפעיל `allow_host_code`.

**שירות HTTP או gRPC.** מודל לציון סנטימנט יושב מאחורי נקודת קצה של HTTP. רשמו אותו כפקודת `http` והוסיפו את המארח שלו לרשימת ההיתר של היציאה:

```yaml
functions:
  - name: score_sentiment
    kind: query
    impl_kind: http
    binding:
      url: https://ml.internal/sentiment
      method: POST
    arguments:
      - name: reviews
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}
          - {name: body, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: sentiment, type: text}
      - {name: score, type: double}
```

**runtime אחר.** כשפרוצדורה משובצת במערכת אחרת, כמו מעבר בגרף שנכתב כהרחבת Neo4j ב-Java, הדרך הישרה היא לרשום את המערכת הזו כמקור של Provisa ולשאול אותה במקומה. Provisa מאחדת את התוצאות עם שאר המודל שלכם בלי להעתיק נתונים.

### ממשל {: #governance_1 }

כל פקודה רצה תחת ההרשאות שלה. הקורא חייב להחזיק זכויות גם לתחום וגם לפקודה. פונקציה שהוצהרה כתבנית ביטוי SQL שונה: היא רצה בתוך השאילתה המנוהלת ולא כקריאה נפרדת, ונושאת בדיוק את אותה אבטחת שורות כמו שאר ההצהרה. כך או כך, ספרייה של צד שלישי שקוראת לפונקציה מוקפת לעולם אינה קוראת שורות שהתפקיד של הקורא אינו יכול לראות.

### ערכת ה-APOC ש-Provisa שולחת {: #the-apoc-set-provisa-ships }

כלי Cypher ומסגרות סוכנים קוראים ל-APOC לפני שהם כותבים Cypher. האינטגרציה של LangChain עם Neo4j, למשל, קוראת את הסכמה של הגרף עם `apoc.meta.data`. Provisa שולחת את קריאות ה-APOC שהכלים האלה מבצעים כהצהרות פקודה על אותו מנגנון, ב-`provisa/core/apoc_commands.yaml`. כל אחת קשורה ב-Cypher לשם ה-APOC שלה, מוצעת ב-SQL בשמה שלה, ומוחרגת מ-GraphQL, REST, MCP ו-SPARQL.

| סוג | שמות APOC | איך היא רצה |
| --- | --- | --- |
| Introspection | `apoc.meta.data`, `apoc.meta.schema`, `apoc.schema.nodes` | פקודת `builtin`, שנענית ממפת התוויות של התפקיד הפועל |
| פונקציות | `apoc.text.join`, `capitalize`, `decapitalize`, `lpad`, `rpad`, `indexOf`; `apoc.coll.sum`, `max`, `min`, `contains`, `toSet`, `union`, `flatten`; `apoc.map.fromLists`; `apoc.date.currentTimestamp`; `apoc.convert.toString`, `toInteger`, `toFloat`, `toBoolean`, `toJson` | פונקציית `sql_expression`, שנדחפת למטה עם השאילתה |
| מעבר | `apoc.path.expand`, `apoc.path.subgraphNodes` | מקומפלת לתבנית באורך משתנה שהן עוברות, אותו SQL רקורסיבי |
| נתיבים | `apoc.path.spanningTree`, `apoc.algo.dijkstra`, `apoc.algo.allSimplePaths` | פקודת `builtin`, שקוראת קשרים צעד אחר צעד עם התפקיד הפועל |
| צמתים וקשרים וירטואליים | `apoc.create.vNode`, `apoc.create.vNodes`, `apoc.create.vRelationship`, `apoc.create.virtual.fromNode`, `apoc.path.elements` | חלק משפת Cypher, מהודר לתוך ה-SQL של ההצהרה |

פקודת `builtin` מריצה קוד שנשלח עם Provisa, הנקוב ב-binding שלה:

```yaml
functions:
  - name: apoc_meta_data
    kind: query
    impl_kind: builtin
    binding:
      callable: apoc.meta.data
    arguments:
      - name: config
        type: json
    language_bindings:
      cypher:
        name: apoc.meta.data
      graphql:
        exclude: true
      rest:
        exclude: true
      mcp:
        exclude: true
      sparql:
        exclude: true
```

ארגומנט יכול להצהיר על ברירת מחדל, כך שקריאה יכולה להשמיט אותו: `apoc.meta.data()` בלי ארגומנט לוקחת את תצורת ברירת המחדל שלה, כפי שגרסאות ישנות של LangChain קוראות לה.

פקודה הנקראת בתוך הצהרת Cypher גדולה יותר נוקבת בעמודות שהיא מניבה, ושאר ההצהרה קוראת אותן. זו ההצהרה ש-LangChain שולחת:

```cypher
CALL apoc.meta.data({sample: $SAMPLE})
YIELD label, other, elementType, type, property
WHERE NOT type = 'RELATIONSHIP' AND elementType = 'node'
  AND NOT label IN $EXCLUDED_LABELS
WITH label AS nodeLabel, collect({property: property, type: type}) AS properties
RETURN {label: nodeLabel, properties: properties} AS output
```

מודל הממשל עושה את הסינון. תפקיד שיכול לקרוא את `Employees` אבל לא את `Payroll` רואה את `Employees` ואת הקשרים שלה בתוצאה. `Payroll` נעדר, וכל Cypher ש-LangChain מייצר אחר כך לא יכול להפנות אליו. הספירות בתשובה הן null, כי קריאת סכמה לעולם אינה סורקת את הנתונים.

פרוצדורות המסלול לוקחות צומת התחלה שההצהרה התאימה עם תווית, תווית שבה המעבר מסתיים ועומק חסום. סוג קשר נעבר החוצה (`TYPE>`), פנימה (`<TYPE`), או בשני הכיוונים כשהמעבר מסתיים בתווית של ההתחלה עצמה:

```cypher
MATCH (p:Person {name: 'Ada'})
CALL apoc.path.subgraphNodes(p, {relationshipFilter: 'KNOWS>', labelFilter: '+Person', maxLevel: 3})
YIELD node
RETURN DISTINCT node.name
```

צומת או קשר וירטואלי קיים רק בתשובה של ההצהרה שיוצרת אותו. השתמשו בו כדי לצייר נתיב כקשת אחת:

```cypher
MATCH (p:Pets)-[:BREED_INFO]->()-[:BREED_ASSIGNMENTS]->()-[:ASSIGNMENT_EMPLOYEE]->(e:Employees)
RETURN p, e, apoc.create.vRelationship(p, 'CARED_FOR_BY', {}, e) AS r
```

שום דבר לא נכתב, לא למודל ולא לסשן הגרף, ולכן ההצהרה לא צריכה זכות כתיבה. המאפיינים שאתם נותנים הם הערכים שהתפקיד שלכם קורא, עם מיסוך. הקצוות יכולים להיות צמתים של המודל, צמתים מסשן הגרף שלכם או צמתים וירטואליים אחרים. הדף Graph מצייר רכיב וירטואלי כמו כל רכיב אחר, והפרטים שלו אומרים שהוא וירטואלי.

| שם | ארגומנטים | צורות |
| --- | --- | --- |
| `apoc.create.vNode` | `labels`, `props` | פונקציה, ופרוצדורה שמניבה `node` |
| `apoc.create.vNodes` | `labels`, רשימה של `props` | פרוצדורה שמניבה `node` אחד לכל מפה |
| `apoc.create.vRelationship` | `from`, `relType`, `props`, `to` | פונקציה, ופרוצדורה שמניבה `rel` |
| `apoc.create.virtual.fromNode` | `node`, `propertyNames` | פונקציה: העתק וירטואלי של צומת עם המאפיינים שאתם נוקבים בהם |
| `apoc.path.elements` | `path` | פונקציה: הצמתים והקשרים של הנתיב ברשימה אחת, לפי הסדר |

לכל רכיב וירטואלי יש מזהה משלו, מספר שלילי שאין לאף צומת או קשר שמור. שניים עם אותו סוג, אותם קצוות ואותם מאפיינים הם אותו רכיב. ב-Neo4j כל קריאה יוצרת רכיב חדש, ו-`apoc.create.virtual.fromNode` שומרת את המזהה של הצומת שהיא מעתיקה.

פונקציה עם מרחב שמות ששום פונקציה לא קשורה אליה, כמו `apoc.util.sleep`, נדחית. הפרוצדורות שפועלות מחוץ למודל רשומות בדף ההתאמה של Cypher עם החלופות שלהן. אלה שאר `apoc.create.*`, שקובעות תוויות ושומרות צמתים, `apoc.periodic.iterate` ו-`apoc.load.*`.
