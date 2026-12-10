=== "Docstring"

    

=== "SDK"

    # Resolvers של קוד

לוגיקה עסקית ב-Python, Node, Go או Rust.

אם כתבתם פעם שרת GraphQL, אתם מכירים את הדפוס הזה. Resolver של קוד הוא פונקציה שעונה עבור סוג אובייקט אחד. ב-GraphQL, פונקציה המסומנת ב-`@table` *היא* ה-resolver של סוג הטבלה שלה. Provisa קוראת לה עם הארגומנטים של השאילתה ומנהלת את מה שחוזר.

מה שונה לעומת resolver שכותבים ידנית:

- **תחת ממשל.** נראות, מסכות וחוקי שורה חלים על השורות שהפונקציה מחזירה, כמו בכל טבלה.
- **באצוות.** פונקציית `@loader` מקבלת את כל המפתחות של join בקריאה אחת, דפוס ה-DataLoader.
- **יודעת מה הקריאה מבקשת.** המסננים, הסדר, המגבלה והעמודות של הקריאה מגיעים לפונקציה כהקשר הקריאה שלה, כדי שתשתמש בהם או תתעלם מהם.
- **בכל מקום.** אותה פונקציה עונה ל-GraphQL, ל-SQL (דרך HTTP, pgwire ו-Arrow Flight), ל-Cypher (דרך HTTP ו-Bolt), ל-gRPC, ל-REST, ל-JSON:API ול-MCP.


Resolvers של קוד הם אחת משלוש הדרכים לכתוב לוגיקה עסקית ב-Provisa. ראו [לוגיקה עסקית ב-Provisa](business-logic.md).

## resolver ראשון {: #an-example }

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

כדי להגיש אותו:

1. הוסיפו מקור `python` והפנו אותו לקוד: חבילת PyPI, commit ב-Git, העלאה או תיקייה (ראו [מאיפה מגיע הקוד](#where-the-code-comes-from)).
2. שמרו אותו. Provisa מתקינה את הקוד, קוראת אותו ומציעה את `regions` כטבלה עם העמודות `code` ו-`name`.
3. Steward רושם את הטבלה בתחום, כאן `sales`, ומעניק אליה גישה כמו לכל טבלה אחרת.

אחר כך קראו אותה ב-GraphQL:

```graphql
{
  regions {
    code
    name
  }
}
```

או ב-SQL:

```sql
SELECT code, name
FROM sales.regions
```

Node עובד באותו אופן, עם תגיות JSDoc וטיפוסי TypeScript; ראו [Node](#node).

כל דוגמה מציגה תחילה את התגית ב-docstring או ב-JSDoc. הלשונית **SDK** שלה מציגה את אותה פונקציה כתובה עם ה-SDK האופציונלי של Provisa: `provisa-sdk` ל-Python, `@provisa/sdk` ל-TypeScript או `provisa.dev/sdk/go` ל-Go, שבו כל תגית היא decorator, עטיפה או רישום. Provisa קוראת את שתי הצורות כאותה פונקציה. ה-SDK מוסיף דבר אחד: בודק הטיפוסים שלכם מחזיק את הפונקציה בכללי התגית שלה בזמן שאתם כותבים, כך ש-`@table` שמחזירה אובייקט אחד או `@loader` בלי הקשר קריאה נכשלים בעורך שלכם ולא כש-Provisa קוראת את הקוד. קוד שאינו מייבא דבר של Provisa ממשיך לעבוד, וצורת ה-docstring נשארת.

## בנייה {: #build }

### למה הופכת פונקציה {: #what-a-function-becomes }

Provisa קוראת את ההצהרות של הקוד עצמו: docstring ורמזי טיפוס ב-Python, תגי JSDoc וטיפוסי TypeScript ב-Node.

| תג | הופך ל |
|---|---|
| `@table` | טבלה. הפונקציה מחזירה רשימה או iterable, וכל איבר הוא שורה. |
| `@command` | פקודה, שמורצת לפי בקשה. |
| `@stream` | טבלה חיה. הפונקציה היא generator, וכל שורה נשלחת ברגע שהיא מופקת. |
| `@columns` | המרת עמודות: אצווה של שורות נכנסת, תוצאה אחת לכל שורה יוצאת. ראו [המרות עמודות](#column-transforms). |

- פונקציה ללא תג מתעלמים ממנה.
- תג ש-Provisa לא מכירה נדחה, וכך גם טיפוס שהיא לא יודעת למפות. הדחייה מפרטת את כל הבעיות בבת אחת, כדי שתתקנו אותן במעבר אחד.

טיפוס השורה קובע את העמודות:

- טקסט, מספרים, ערכים בוליאניים, תאריכים וחותמות זמן ממופים לסוגי העמודות שלהם. רשימות נשארות רשימות, ואובייקטים מקוננים הופכים לטיפוסים בעלי שם.
- ב-Python, טיפוס שורה הוא dataclass, `TypedDict`, `NamedTuple`, מודל Pydantic או כל מחלקה עם שדות מוערכי טיפוס. שורות של מודל Pydantic נשלחות כפי ש-`model_dump(by_alias=True)` נותן אותן, כך ששדה עם alias הופך לעמודה הנקראת בשם ה-alias שלו.
- ב-TypeScript, טיפוס שורה הוא interface, כינוי טיפוס (type alias) או מחלקה.
- פונקציית `@table` יכולה גם להחזיר או להפיק Arrow במקום שורות: `Table`, `RecordBatch` או `RecordBatchReader` של pyarrow ב-Python, או `Table` או `RecordBatch` של apache-arrow ב-Node. Arrow נשלח כמות שהוא, העמודות שלו מותאמות לאלה של טיפוס השורה לפי שם, וכל עמודה שטיפוס השורה אינו מצהיר עליה נזרקת. Python ממירה כל עמודה לסוג המוצהר שלה; ב-Node לכל עמודה חייב כבר להיות הסוג הזה.
- עמודה עשרונית מחזיקה עד 29 ספרות שלמות ו-9 ספרות אחרי הנקודה. ערך עם יותר נדחה בשמו ואינו מעוגל לעולם.
- התיעוד של שדה עצמו הופך לתיאור העמודה שלו כשרושמים את הטבלה: `Field(description=...)` של Pydantic, או הערת תיעוד על מאפיין ב-TypeScript.
- טיפוס שורה רופף (`Any` או `dict` ב-Python, `any`, `unknown` או `Record` ב-TypeScript) אין לו עמודות לקרוא, ולכן הוא נדחה ונוקב בפונקציה. הצהירו על שורה מוקלדת ששדותיה הם העמודות. שדה בודד של שורה מוקלדת יכול להיות רופף; הוא הופך לעמודת JSON.

### תגיות על טבלה {: #table-tags }

שורת `@table` יכולה לשאת את התגיות של הטבלה: `@table tags=a,b,c`. Provisa מחילה אותן כשהטבלה נרשמת לראשונה, כתגיות שהמקור סיפק. התחביר זהה בכל שפה. כל SDK כותב את אותה שורה מרשימת שמות: `@table(tags=["a", "b"])` ב-Python, `table(fn, { tags: ["a", "b"] })` ב-TypeScript, `provisa.Tags("a", "b")` שניתן ל-`provisa.Table` ב-Go, ו-`table!(f, tags = ["a", "b"])` ב-Rust.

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

- כל שם הוא תגית שכבר קיימת, מובנית או כזו שהארגון שלכם יצר, וחלה על טבלה. הרישום דוחה כל תגית אחרת ונוקב במקור ובתגית.
- הן מוחלות פעם אחת, ברישום הראשון של הטבלה. סנכרון מאוחר יותר של הקוד אינו מחיל אותן שוב ואינו מסיר אותן, כך שתגית שמישהו הסיר נשארת מוסרת.
- כתבו `tags=` פעם אחת לכל פונקציה, השמות מופרדים בפסיקים בלי רווחים. `tags=` שני, שם ריק, שם שנכתב פעמיים או טקסט אחר אחרי `@table` נדחים, תוך ציון הפונקציה.
- התגיות הן על הטבלה. עמודה אינה מקבלת תגית בדרך הזו.

### פרמטרים {: #parameters }

פונקציית `@table` או `@stream` לוקחת עד שני פרמטרים, בסדר הזה:

- **הקלטים שלה**: אובייקט אחד ששדותיו הם הפרמטרים של הטבלה. ב-Python זה dataclass, `TypedDict`, `NamedTuple` או מודל Pydantic; ב-TypeScript, interface או כינוי טיפוס.
- **הקשר הקריאה שלה**: `ReadContext`, מה שהקריאה מבקשת מהשורות (ראו [הקשר הקריאה](#read-context)).

אפשר להשמיט כל אחד מהם. כל חתימה אחרת נדחית ונוקבת בפונקציה. זו מדרגת חשבון אחד:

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

כל שדה באובייקט הקלטים הוא פרמטר. ב-GraphQL פרמטר הוא ארגומנט של שדה:

```graphql
{
  churnRisk(account_id: "A-1042") {
    score
    reasons
  }
}
```

ב-SQL הוא תנאי `_nf_`:

```sql
SELECT score, reasons
FROM accounts.churn_risk
WHERE _nf_account_id = 'A-1042'
```

- שדה בלי ברירת מחדל הוא חובה. קריאה שמשמיטה אותו נדחית לפני שהקוד שלכם רץ.
- שדה עם ברירת מחדל הוא אופציונלי. השמיטו אותו וברירת המחדל שלכם חלה.
- התיעוד של שדה עצמו (`Field(description=...)` של Pydantic, הערת תיעוד על מאפיין ב-TypeScript) הופך לתיאור הפרמטר שלו.
- Steward עדיין יכול להפוך פרמטר אופציונלי לחובה.
- פרמטר הוא קלט, לעולם לא מסנן. שדה ששמו כשם עמודת החזרה, כמו `region`, הוא הקלט `_nf_region`. תנאי על העמודה `region` מגיע לפונקציה דרך הקשר הקריאה שלה.

פקודות ופונקציות `@columns` שומרות על הפרמטרים שלהן, כל אחד ארגומנט משלו.

### מה מגיע לפונקציה {: #what-reaches-your-function }

קריאה מקבלת את הקלטים של הקריאה ואת הקשר הקריאה שלה, ולא דבר אחר מהבקשה. הפונקציה שלכם אינה רואה לעולם מי שואל. הזהות והתפקידים של הקורא נשארים אצל Provisa, שמנהלת את השורות שהפונקציה מחזירה.

### הקשר הקריאה {: #read-context }

פונקציה שמצהירה על פרמטר `ReadContext` מקבלת מידע על מה שהקריאה מבקשת משורותיה:

| שדה | מחזיק |
|---|---|
| `filters` | כל תנאי שהקריאה מציבה על עמודת החזרה: `column`, `op` (`eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `in`, `like`) ו-`value` |
| `order_by` | מפתחות המיון של הקריאה: `column`, `descending`, `nulls_first` |
| `limit` | המספר המרבי של שורות שהקריאה שומרת, כשההיסט שלה כלול; אין כשכל השורות נספרות |
| `columns` | עמודות ההחזרה שהקריאה נוקבת בהן |
| `keys` | מפתחות ה-join של `@loader` (ראו [מפתחות באצוות](#batched-keys)); אין בכל מקרה אחר |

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

ב-TypeScript, `import type { ReadContext } from "@provisa/services"`. ב-Go, הפרמטר אחרי ה-struct של הקלטים הוא `provisa_services.ReadContext`, ושדותיו `Filters`, `OrderBy`, `Limit` (nil כשכל השורות נספרות), `Columns` ו-`Keys`.

כל מה שבהקשר הוא רמז. Provisa מחילה את ההצהרה כולה על השורות שהפונקציה מחזירה, ולכן פונקציה יכולה להתעלם מכל חלק בו, או להקל על מסנן, ועדיין להחזיר את התשובה הנכונה. כלל אחד חל על המגבלה:

- **אם אתם מחילים את המגבלה, החילו קודם כל מסנן ואת הסדר.** אחרת התעלמו ממנה. פונקציה שחותכת למגבלה לפני מסנן תשאיר ל-Provisa מעט מדי שורות.

Provisa נותנת מגבלה רק כשהקריאה מגבילה את שורות הטבלה עצמה: קריאה של הטבלה לבדה, בלי קיבוץ, צבירה, חלון או `DISTINCT`, שבה כל תנאי הוא אחד המסננים וכל מפתח מיון הוא עמודה. מסנן ניתן כשהוא משווה עמודת חזרה עם ערך, בתנאי שמחובר לאחרים ב-`AND`. תנאי תחת `OR` או `NOT`, או על ביטוי, אינו ניתן, וכך גם מגבלה שאחריו.

ההקשר תקף לקריאה שהולכת ישר לפונקציה שלכם, ולקריאה שמנוע שולח אל המארח של מקור בנוי. קריאה שמנחיתה את הטבלה שלכם נותנת הקשר ריק, והפונקציה שלכם מחזירה את הטבלה כולה עבור הקלטים שלה (ראו [קריאת טבלה](#reading-a-table)).

### מפתחות באצוות: `@loader` {: #batched-keys }

join יכול להגיע לטבלת קוד, כששורות של טבלה אחרת מספקות את הפרמטרים שלה: לקוחות שצורפו לציון הנטישה שלהם, למשל. כברירת מחדל Provisa קוראת לפונקציה פעם אחת לכל קבוצה נפרדת של קלטים שהשורות המצורפות נותנות, ושולחת את כל הקריאות האלה ל-worker בבקשה אחת.

פונקציה המסומנת `@loader` נקראת פעם אחת לאצווה במקום, הדפוס ש-DataLoader של GraphQL הפך מוכר.

- **מה היא מקבלת.** מפתחות האצווה מגיעים בהקשר הקריאה שלה, `context.keys`: hash, מילון (אובייקט ב-TypeScript) מגיבוב יציב של כל מפתח אל המפתח עצמו. מפתח הוא אובייקט JSON שמחזיק את ערכי השורות המצורפות עבור הקלטים של הפונקציה. אובייקט הקלטים עצמו נשאר בברירות המחדל שלו.
- **ללא כפילויות.** כל שילוב נפרד של ערכים מופיע פעם אחת.
- **דליל.** שדה בלי ערך נשמט מהמפתח, כך שברירת המחדל של הפונקציה עצמה חלה, כמו בקריאה בודדת.
- **מה היא מחזירה.** hash מכל מפתח שניתן לה אל שורות המפתח הזה: שורות רגילות של הטבלה, אפס או רבות. Provisa נותנת את שורות כל מפתח לכל שורה מצורפת שחלקה את המפתח.
- **מותאם לפי hash.** הפונקציה ממלאת בברירות מחדל את השדות החסרים של מפתח דליל, ולכן הערכים שהיא רואה שונים מאלה של השורה המצורפת. Provisa מחשבת את ה-hash, והפונקציה רק מחזירה את המפתחות שניתנו לה.
- **מוקלד כרגיל.** הפונקציה עדיין מצהירה על טיפוס השורה שלה לבדו, רשימת שורות. ל-Go אין איחוד של רשימה ו-hash, ולכן loader ב-Go מצהיר על `map[string][]T` (ראו [Go](#go)).
- **גודל אצווה.** הגבילו אותו, כמו ש-`maxBatchSize` של DataLoader עושה, עם `@loader 100` במקום `@loader`. Provisa מפצלת אז את המפתחות לאצוות בגודל הזה וממזגת את התשובות לפי hash. בלי גודל, אצווה אחת מחזיקה כל מפתח.
- **נדחה.** `@loader` בלי פרמטר `ReadContext`, גודל שאינו מספר שלם חיובי, שני גדלים בפונקציה אחת, ו-`@loader` על כל דבר שאינו `@table`.

השתמשו ב-`@loader` כשקריאה אחת על הרבה מפתחות עדיפה על הרבה קריאות על מפתח אחד:

- הרצת מודל על אצווה שלמה במעבר וקטורי אחד.
- איגוד בקשות ל-API או למודל שפה שמקבל קלטים רבים בבת אחת.
- הכנה פעם אחת לכל אצווה, כמו טעינת מודל או פתיחת חיבור.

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

    `@table(loader=100)` הוא `@loader 100`.

כשמצרפים אותו לטבלת לקוחות, ההקשר שלו מחזיק מפתחות כמו `{"9f2c...": {"customer_id": "637", "plan": "pro", "region": "EU"}, "41ab...": {"customer_id": "638"}, ...}`. המפתח השני נושא רק את `customer_id`, ולכן ה-plan וה-region שלו מקבלים את ברירות המחדל. הפונקציה מחזירה `{"9f2c...": [...], "41ab...": [...], ...}`.

### המרות עמודות: `@columns` {: #column-transforms }

פונקציה המסומנת `@columns` מחשבת עמודות חדשות מהעמודות של שורות שכבר יש לכם, כמו פיצול כתובת לחלקיה, סיווג תיאור או העשרת שם. היא לוקחת אצווה של שורות ומחזירה תוצאה אחת לכל שורה, באותו סדר.

כל פרמטר הוא עמודת קלט אחת, שניתנת כרשימה של ערכי האצווה הזו לפי סדר השורות. הפונקציה מחזירה רשימה עם אובייקט אחד לכל שורת קלט, והשדות של האובייקט הם עמודות הפלט. ב-Python:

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

ב-TypeScript, הצהירו עליה כ-`clean_address(raw_address: string[]): Promise<Address[]>` עם `@columns` ב-JSDoc שלה.

אתם רושמים אותה כפקודה, אחת אחת כמו כל פקודה אחרת. בדף **Commands**, בחרו את המקור, ופונקציות ה-`@columns` שלו מוצעות לבחירה. ההצהרה של הפונקציה מספקת את עמודות הקלט והפלט. רשמו אותה בתחום עם התפקידים שרשאים להשתמש בה.

החילו אותה ברשימת select, ועמודות הפלט שלה תופסות את מקום הקריאה:

```sql
SELECT id, clean_address(raw_address) FROM suppliers
```

זה עונה `id, street, city, country`. שנו את שמות הפלטים בשאילתה חיצונית אם אתם צריכים שמות אחרים. הקריאה חייבת להיות פריט ברשימת ה-select של ההצהרה עצמה או של CTE (ראו [המרות עמודות ב-CTE](#column-transforms-in-ctes) להלן). קריאה ב-`WHERE`, ב-`JOIN`, ב-`GROUP BY` או בתוך ביטוי אחר נדחית, וכך גם alias על הקריאה. כל עמודת פלט היא שלב בעל שם בלינאז' של ההטלה.

**זרימה.** המרות עמודות זורמות. ההצהרה קוראת את הקלט שלה כ-Arrow record batches; כל batch נחתך ל-1,000 שורות לפני שהוא נשלח ל-worker, ועמודות הפלט של ה-worker מועברות הלאה ברגע שה-batch נענה. התוצאה אינה ממומשת כולה לעולם, ולכן הזיכרון נשאר שטוח לא משנה מספר השורות, והשורות הראשונות מגיעות לקורא לפני שהאחרונות נקראות. הסדר נשמר.

ה-workers מריצים batches במקביל כשמגדירים יותר מאחד בטופס של המקור (`workers` ב-mapping שלו, ראו [מצב dev ו-workers](#workers)); כל worker נוסף מוסיף תפוקה. פונקציה שאינה שומרת מצב בין קריאות נהנית הכי הרבה. batch שנענה במספר תוצאות שונה ממספר השורות שניתנו לו נדחה, תוך ציון הפונקציה.

הפונקציה יכולה לקרוא לשירותים של Provisa, ביניהם שירות ה-LLM, כך שקריאה אחת למודל יכולה לנקות, לסווג או להעשיר אצווה שלמה. כל קריאה נמדדת ומוגבלת מול המקור כמו כל קריאה אחרת שלו ([קריאה למודל](#calling-a-model)).

view שמחיל המרת עמודה מונחת, בין אם הצהרתם עליו תצוגה ממומשת ובין אם לא. Provisa בונה אותו כפי שהיא בונה תצוגה ממומשת, קוראת לפונקציה על שורות ה-view באצוות ושומרת את התוצאה, וה-view נקרא מהטבלה השמורה הזו. הצהרה יכולה אז לסנן, לצרף או לקבץ לפי עמודות הפלט כמו בכל עמודה אחרת. הפלטים מחושבים שוב בכל פעם שה-view מתרענן, כפי שהעדכניות שלו מצהירה. אין להם לוח זמנים משלהם.

#### המרות עמודות ב-CTE {: #column-transforms-in-ctes }

המרת עמודה יכולה להופיע גם בביטוי טבלה משותף (CTE). ה-CTE הופך לשלב מבוים. Provisa מריצה אותו לבדו תחילה, קוראת את הקלט שלו, שולחת את השורות לפונקציה באצוות של 1,000 שורות ומנחיתה את השורות המועשרות בטבלה זמנית של ההפעלה. שאר ההצהרה רצה אז מול הטבלה הזו.

```sql
WITH enriched AS (
    SELECT id, region, clean_address(raw_address) FROM suppliers
)
SELECT region, COUNT(*) AS n
FROM enriched
WHERE country = 'DE'
GROUP BY region
```

המסנן `WHERE country = 'DE'` אינו יכול להידחף מעבר להמרה (העמודה מחושבת), ולכן הוא רץ אחרי שה-CTE מבוים. אבל תנאים על עמודות קלט יכולים להידחף לקריאה של ה-CTE, ומפתח join מחלק אחר של ההצהרה יכול להגביל את שורות ה-CTE לפני שהפונקציה נקראת, כך שרק השורות שההצהרה משתמשת בהן בפועל מועשרות.

שני כללי דחיפה חלים:

- תנאי על עמודת קלט שערכו ידוע לפני שההצהרה רצה (ליטרל, פרמטר קשור, משתנה הפעלה) נדחף מיד לקריאה של ה-CTE.
- כש-CTE מצורף ב-inner join ליחס אחר על עמודות הקלט שלו, הצד ההוא רץ ראשון והמפתחות שלו מגבילים את הקריאה של ה-CTE.

כל כלל מוחל רק היכן שהוא משאיר את התשובה ללא שינוי. תנאי על עמודת פלט מחושבת, תנאי תחת `OR` ו-outer join אינם מפעילים דחיפה.

הצהרות בלי המרת עמודה מתקמפלות ורצות בדיוק כמו תמיד; לוגיקת ההבימוי נכנסת לפעולה רק כשקוראים להמרה.

### כתיבה לטבלה: פקודות {: #writes }

כתיבות SQL ו-GraphQL לטבלת קוד הולכות לפקודות של המקור שלה. `@command` קשורה לפעולה של טבלה לפי טיפוס הקלט שלה:

| פעולה | הפקודה לוקחת |
|---|---|
| `INSERT` | `rows`: רשימה של טיפוס השורה של הטבלה |
| `UPDATE` | `keys` ו-`changes`: רשימה של ערכי המפתח הראשי של הטבלה, ואז אובייקט עם חלק משדות טיפוס השורה, כל אחד אופציונלי |
| `DELETE` | `keys` |

ערך מפתח הוא אובייקט של עמודות המפתח של הטבלה, או הערך עצמו כשהמפתח הוא עמודה אחת. הטבלה זקוקה למפתח ראשי לעדכון או למחיקה.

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

כתיבה עובדת כמו בכל טבלה:

- כתיבה מנוהלת כמו כל כתיבה: הגבלת הכתיבה של התפקיד נוקבת בעמודות שהוא רשאי לקבוע, וחוקי השורה שלו מתווספים ל-`WHERE` של עדכון או של מחיקה.
- שורות `INSERT` מגיעות לפקודת ההוספה באצוות.
- `UPDATE` או `DELETE` קוראים תחילה את השורות שהם נוגעים בהן: קריאה רגילה של עמודות המפתח של הטבלה מעל ה-`FROM` וה-`WHERE` של ההצהרה עצמה, כולל joins, מנותבת כמו כל קריאה. הפקודה נקראת אז עם המפתחות האלה. עדכון ש-`SET` שלו מחושב לכל שורה (`SET total = total * 2`) נקרא פעם אחת לכל קבוצה נפרדת של שינויים.
- הספירה המושפעת היא מספר השורות שנכתבו או המפתחות שניתנו.
- מוטציית GraphQL על הטבלה הולכת באותה דרך.
- הקריאה וההפעלה אינן טרנזקציה אחת, ולכן שורה יכולה להשתנות בין השתיים.

כששתי פקודות מתאימות לפעולה אחת, סמנו את הנכונה ב-`@insert <table>`, ב-`@update <table>` או ב-`@delete <table>`, כש-`<table>` היא פונקציית ה-`@table` של הטבלה. שתי פקודות שמתאימות בלי תגית נדחות כשרושמים את הטבלה, וכך גם תגית על פקודה שאינה מתאימה. כתיבה לטבלה שאין לה פקודה קשורה נדחית ונוקבת בפעולה.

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

    `@command(update="orders")` ו-`@command(delete="orders")` הן שתי האחרות.

### קישור בין שתי טבלאות: resolvers של קוד {: #code-resolvers }

לפעמים ערכי עמודות שווים אינם אומרים אילו שורות של שתי טבלאות שייכות יחד. חנות יושבת בתוך אזור, מסמך דומה למסמך אחר, או ששם כמעט תואם. Resolver של קוד מכריע בזה באלגוריתם שלכם. זו `@query` שלוקחת את טבלת המקור ואת טבלת היעד כשני פרמטרי הטבלה שלה, בסדר הזה, ומחזירה שורה אחת לכל התאמה. כל שורה נושאת את המפתח של כל צד וכל עמודה אחרת שאתם מחשבים, כמו ציון.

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

רשמו את הפונקציה כפקודה. אחר כך, בדף Relationships, הוסיפו קשר שסוג היעד שלו הוא **Code resolver**. בחרו את טבלת המקור ואת המפתח שלה, את טבלת היעד ואת המפתח שלה, את ה-resolver, ואת העמודות של שורותיו שמחזיקות כל מפתח. Provisa שומרת את הבחירה כאובייקטים מסוגים שכבר יש לה:

- תצוגה ממומשת מעל הקריאה של ה-resolver, `SELECT * FROM stores_in_regions('retail.stores', 'geo.regions') AS m`, בשם המזהה שנתתם;
- `<id>`, קשר junction מטבלת המקור לטבלת היעד דרך התצוגה הזו. Cypher מגיש אותו כקשת אחת הנקראת במזהה באותיות רישיות, עם שאר עמודות ההתאמה כמאפיינים שלה: `MATCH (s)-[m:STORE_REGIONS]->(r) RETURN s.id, m.score, r.name`. GraphQL מגיש אותו כשדה הנקרא במזהה שמגיע לשורות היעד שהותאמו: `stores { store_regions { name } }`. הציון אינו שדה GraphQL; קראו אותו ב-Cypher. התצוגה אינה צומת Cypher.

- **מונחת.** ההתאמות נשמרות כטבלה. Provisa מחשבת אותן שוב כשאחת הטבלאות משתנה, ולכל המאוחר אחרי מרווח הרענון. תצוגה מעל קריאה לפקודה סופרת את הטבלאות שהקריאה מקבלת כקלטים שלה. אי אפשר לחשב את ההתאמות בכל פעם שהן נקראות: Provisa מריצה קריאה לפקודה לפני שהיא מרחיבה את התצוגות שהצהרה קוראת, ולכן תצוגה שמוחזקת רק כ-SQL לעולם לא הייתה קוראת ל-resolver שלה.
- **מנוהלת.** הבנייה קוראת את שתי הטבלאות כמנהל הארגון, כמו הבנייה של כל תצוגה ממומשת. עמודה של התצוגה גלויה לתפקידים שרואים את שני המפתחות. מעקב אחר `<id>` קורא את התצוגה ואת טבלת היעד תחת חוקי השורה ונראות העמודות של הקורא עצמו.
- **נדחית.** פקודה שאינה `@query` של קוד, שאינה לוקחת בדיוק שתי טבלאות, שלוקחת ארגומנט אחר, או ששורותיה חסרות אחד המפתחות נדחית כששומרים את הקשר, עם הסיבה.
- **דבר אחד.** התצוגה והקשר נושאים את המזהה של הקבוצה, ואתם משנים או מסירים אותם רק כקבוצה. דף Relationships מציע **Change code resolver** ו-**Retire code resolver** על הקשר. עריכה או מחיקה של אחד מהם בדף משלו נדחית, ונוקבת בקבוצה. הסרת הקבוצה מסירה את שניהם, ושמותיהם נשארים תפוסים.

#### שמירת ההתאמות באופן מצטבר: `@change` {: #code-resolver-change }

כברירת מחדל כל רענון מריץ את ה-resolver שוב ומחליף את כל ההתאמות. כשזה עולה יותר מדי, הוסיפו פונקציה שנייה לאותו מקור, המסומנת `@change`. Provisa מבקשת אז ממנה רק את ההתאמות שהשתנו מאז הריצה האחרונה.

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

ה-`Store` וה-`Region` של הפונקציה עצמה נוקבים רק בעמודות המפתח שהיא קוראת.

ארבע שורות התגיות קובעות את מה שרק אתם יודעים.

| שורה | קובעת |
|---|---|
| `table=` | הטבלה המונחת שהפונקציה הזו שומרת עדכנית. ב-resolver של קוד זה המזהה שנתתם לקבוצה. |
| `key=` | העמודות שמזהות התאמה אחת, מופרדות בפסיקים. |
| `removed=` | העמודה שהיא true כשהתאמה אינה תקפה עוד. |
| `cursor=` | העמודה שערכה מסדר את השינויים. |

הפונקציה לוקחת את שתי הטבלאות של ה-resolver ופרמטר נוסף אחד, הסמן (cursor). Provisa מעבירה את ערך הסמן הגדול ביותר ששמרה אחרי הריצה המוצלחת האחרונה. הפונקציה שלכם מחזירה את ההתאמות ששונו אחריו. Provisa מבצעת upsert לכל שורה שהוחזרה לפי המפתח שלה ומוחקת את המפתח של שורה שעמודת ה-removed שלה true. הפונקציה אינה לומדת לעולם היכן ההתאמות נשמרות.

בריצה הראשונה ובכל בנייה מחדש מלאה Provisa אינה מעבירה סמן, והפונקציה שלכם מחזירה כל התאמה. פונקציה אחת משרתת את שני המקרים, ולכן כתבו את הענף ללא סמן כך שיחזיר את התוצאה המלאה.

הפעילו זאת בטופס של ה-code resolver בדף Relationships. סמנו **Keep matches incrementally**, ואז קבעו **Whole rebuild every (seconds)**. המרווח נדרש. בנייה מחדש מלאה מתקנת כל מה שהשינויים החמיצו, ו-Provisa לא תשמור את ההגדרה בלעדיו. רענון מלא של התצוגה על ידי מנהל הוא גם בנייה מחדש מלאה.

לתצוגה שאתם מגדירים בעצמכם מעל פקודת קוד יש אותה הגדרה בלשונית **Load** שלה, בשם **Incremental maintenance** עם **Whole rebuild every (seconds)** משלה.

- **לא זמין בלי `@change`.** כשהמקור של ה-resolver אינו מצהיר על פונקציית `@change` לטבלה, התיבה מושבתת וסמל העזרה שלה אומר זאת. שמירה שמפעילה אותה בדרך אחרת, כמו ה-API, נדחית באותה סיבה.
- **כבוי פירושו מלא.** כשההגדרה כבויה, כל רענון מריץ את הפונקציה של ה-resolver עצמו ו-`@change` לעולם אינה נקראת.
- **תוצאות שנדחות.** רענון נכשל, אינו מחיל דבר ושומר את הסמן הישן כששורה שהוחזרה חסרה עמודת מפתח, כשמפתח מופיע פעמיים בתוצאה אחת, או כשסמן שהוחזר קודם לסמן השמור. השגיאה האחרונה של התצוגה נוקבת בפונקציה ובפגם של השורה.

### מאיפה מגיע הקוד {: #where-the-code-comes-from }

- **חבילה.** חבילת npm עבור Node, חבילת PyPI עבור Python, או מודול Go עבור Go, בגרסה מדויקת (גרסת מודול Go היא `v1.2.0`).
- **מאגר Git.** commit מלא של 40 תווים, עם תת-תיקייה אם הקוד אינו בשורש.
- **העלאה.** `.zip`, `.tgz` או `.tar.gz` של הקוד.
- **תיקייה במחשב שלכם.** **Choose folder** דוחס את התיקייה בדפדפן שלכם, בלי `node_modules`, `.venv`, `__pycache__` ו-`.git`, ומעלה אותה כארכיון של המקור. בדפדפן שיכול לשמור את התיקייה (Chrome, Edge), **Save** דוחס ושולח אותה שוב; דפדפן אחר מבקש מכם את התיקייה שוב.
- **ספרייה בשרת.** בהתקנה של ארגון אחד, ספרייה תחת אלה שהמפעיל מתיר. היא נקראת היכן שהיא, ולכן עריכה נקראת בשאילתה הבאה. שרת של ארגונים רבים דוחה אותה.

כל מקור קוד מלבד התיקייה בשרת מקובע, כך שהמקור מריץ בדיוק את מה שנשמר.

- **מודול כניסה.** כשלקוד Python יש יותר ממודול עליון אחד, ציינו את זה שדרכו נכנסים.
- **חבילה.** קוד Go הוא מודול; הפונקציות שלו הן אלה של חבילה אחת, חבילת השורש של המודול אלא אם ציינתם אחרת לפי הספרייה שלה (`feeds`).
- **פתיחה ב-VS Code.** ספרייה בשרת נפתחת ב-VS Code המותקן שלכם; מקור Git נפתח ב-commit שלו ב-vscode.dev. לחבילה או להעלאה אין קישור כזה.

### התקנת תלויות {: #installing-dependencies }

קוד עם תלויות צריך lockfile, וכל התקנה עוקבת אחריו בדיוק. בלעדיו, חבילה שמצהירה על תלויות נדחית, והדחייה מבקשת להוסיף אחד.

| Runtime | Lockfile |
|---|---|
| Node.js | `package-lock.json` או `npm-shrinkwrap.json` |
| Bun | `bun.lock` או `bun.lockb` |
| Deno | `deno.lock` |
| Python | `uv.lock` (עם `pyproject.toml` שלו), `pylock.toml`, או `requirements.txt` עם `--hash` בכל שורה |
| Go | `go.sum` |

- **נישא או ניתן.** קוד שנושא lockfile משלו מתקין ממנו: מאגר Git, העלאה או תיקייה שיש בהם אחד, או חבילת npm שהמחבר שלה פרסם `npm-shrinkwrap.json` (npm אינו מפרסם לעולם `package-lock.json`). רוב חבילות npm, וחבילות Python מ-PyPI, אינן נושאות אחד, ולכן ספקו lockfile לצדן.
- **למה זה חשוב.** בלעדיו, שתי התקנות של אותו קוד יכולות להיות שונות, ובדיקה שעוברת היום יכולה להיכשל מחר בגלל גרסה חדשה של תלות.
- **אימג' שנבנה כבר קבוע.** משעה ש-[בניתם את האימג' של המקור](#running-on-a-remote-host), התלויות שלו בתוכו. lockfile חשוב למצב dev ולכל בנייה חדשה.
- **בלי סקריפטי התקנה.** npm מתקין עם `--ignore-scripts`, ו-Python מתקינה wheels בלבד, ולעולם אינה בונה מ-source distribution. Go אינה מריצה קוד בזמן שהיא מביאה מודולים, וכל מודול נבדק מול `go.sum` של הקוד; מודול ש-go.sum אינו מכסה נדחה בשמו.
- **ה-registries שלכם.** חבילות מגיעות מ-registries של npm, מאינדקסי PyPI, מ-proxies של מודולי Go ומאחסוני Git של הארגון שלכם, שמוזנים פעם אחת תחת **Admin → Package registries**. ה-registry הציבורי של npm, PyPI וה-proxy הציבורי של מודולי Go אינם דורשים רשומה. ראו [Package Registries](package-registries.md).
- **במטמון.** התקנה נשמרת במטמון לפי hash התוכן של הקוד, כך שאותו קוד מותקן פעם אחת.

טופס המקור מציג קישור לחלק העזר של השפה שבחרתם: Python, Node, Go, Rust או Spark. הקישור נפתח בדף Docs שבתוך האפליקציה, בחלק הזה.

### Node {: #node }

- קוד Node רץ על Node.js, Bun או Deno, לפי בחירתכם.
- התגים נכתבים ב-JSDoc, והטיפוסים מגיעים מ-TypeScript.

החשבון המדורג ב-TypeScript:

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

    כל עטיפה מחזירה את הפונקציה שניתנה לה. הטיפוס שלה נושא את התגית, וזה כל מה שההצהרות שומרות ממנה, ולכן הייצוא הוא `const`.

ה-`churnScore` באצוות ב-TypeScript:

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

    `{ loader: 100 }` הוא `@loader 100`.

### Go {: #go }

- קוד Go רץ כתוכנית אחת: Provisa מהדרת את החבילה שלכם אל המארח שלה פעם אחת לכל גרסה של הקוד, עם toolchain ה-Go המוצמד (1.27.3). `go.mod` שמבקש Go חדש יותר נדחה.
- תגיות הולכות בהערת התיעוד, כל אחת בשורה משלה, והטיפוסים באים מחתימת הפונקציה. פונקציה מיוצאת מוצעת; מתודה או פונקציה שאינה מיוצאת אינן.
- פונקציה לוקחת תחילה `context.Context` אופציונלי, שמתבטל כשהקריאה נעצרת, אחר כך struct אחד של הקלטים שלה, ואז את הקשר הקריאה, `provisa_services.ReadContext`. אפשר להשמיט כל אחד משלושתם. שדה מצביע של הקלטים הוא קלט אופציונלי; כל שדה אחר נדרש.
- שדה נקרא כפי ש-`encoding/json` קורא לו: תגית ה-`json` שלו, ואחרת שמו ב-Go.
- `@table` מחזירה `[]T`, `([]T, error)`, `iter.Seq[T]` או `iter.Seq2[T, error]`. `@stream` מחזירה `iter.Seq2[T, error]`; שורה שהיא מפיקה עם שגיאה מסיימת את הזרם עם השגיאה הזו.
- טיפוס `string` עם קבועים משלו הוא enum שלהם; `time.Time` הוא חותמת זמן.
- `@loader` לוקחת את הקשר הקריאה ומחזירה `map[string][]T`, ה-hash של כל מפתח שניתן לה אל שורות המפתח הזה, עם שגיאה או בלעדיה. ל-Go אין איחוד של רשימה ומפה, ולכן קריאה שאינה של join אינה נותנת מפתחות, והשורות של ה-loader הן אלה של כל מפתח שהיא עונה עליו.
- `@discover` אינה מוצעת ל-Go: היא נקראת ממקור קוד של Python בלבד.

החשבון המדורג ב-Go:

=== "Doc comment"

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

לשונית ה-SDK רושמת את הפונקציה עם `provisa.dev/sdk/go`, מודול רגיל ש-`go.mod` שלכם דורש ו-`go.sum` מצמיד. רישום הוא `var _ =` ברמת החבילה שערכו נוקב בפונקציה מיוצאת ברמה העליונה של החבילה; Provisa קוראת אותו כתגיות שהוא מייצג, בכל שם שניתן לייבוא:

| רישום | תגית |
|---|---|
| `provisa.Table[I, R](F)`, `provisa.Stream[I, R](F)` | `@table`, `@stream` |
| `provisa.Command(F)`, `provisa.Query(F)`, `provisa.Columns(F)` | `@command`, `@query`, `@columns` |
| `provisa.OnStart(F)`, `provisa.OnStop(F)`, `provisa.Health(F)` | `@on-start`, `@on-stop`, `@health` |
| `provisa.Change(F, "t", []string{"k"}, "removed", "seq")` | `@change table=t`, `key=k`, `removed=removed`, `cursor=seq` |
| אפשרות `provisa.Requires("NAME")`, `provisa.Requires("NAME", provisa.Secret)` | `@requires NAME`, `@requires NAME:secret` |
| אפשרות טבלה `provisa.Loader()`, `provisa.Loader(N)` | `@loader`, `@loader N` |
| אפשרות פקודה `provisa.Insert("t")`, `provisa.Update("t")`, `provisa.Delete("t")` | `@insert t`, `@update t`, `@delete t` |

- `I` הוא struct הקלטים, `provisa.NoInputs` כשהפונקציה אינה לוקחת קלטים, ו-`R` היא השורה. Go אינה מסיקה אף אחד מהם דרך האילוצים של ה-SDK, ולכן אתם כותבים אותם.
- המהדר בודק את החתימה של פונקציית `Table`, `Stream`, `OnStart`, `OnStop` או `Health` מול כללי התגית שלה. פונקציית פקודה, שאילתה, המרת עמודה או שינוי יכולה לקבל כל פרמטרים, ולכן Provisa בודקת אותן כשהיא קוראת את הקוד.
- הארגומנטים של כל אפשרות הם קבועים. רישום שנוקב ב-closure, במתודה או במשתנה, אפשרות שאינה קבוע, וקריאת SDK מחוץ לרישום ברמת החבילה נדחים, תוך ציון כל אחד.
- `provisa.TableRef[Row]` היא טבלה שפקודה או שאילתה לוקחות. מקור של הערות תיעוד מצהיר במקום זאת על טיפוס `TableRef` גנרי משלו; Provisa מכירה כל אחד לפי שמו.
- כינויי העמודות `provisa.Text`, `BigInt`, `Double`, `Boolean`, `Timestamp` ו-`Json` הם טיפוסי ה-Go שהם נוקבים בהם.
- `provisa.ReadContext` הוא הקשר הקריאה ש-SDK מקבל, זהה ל-`provisa_services.ReadContext`; Provisa נותנת לפונקציה כל אחד מהם.

### Rust {: #rust }

- קוד Rust הוא crate של ספרייה. Provisa מהדרת את ה-crate שלכם אל המארח שלה פעם אחת לכל גרסה של הקוד, עם toolchain ה-Rust המוצמד. `rust-version` חדש מה-toolchain הזה נדחה.
- תגיות הולכות בהערת התיעוד `///`, כל אחת בשורה משלה, והטיפוסים באים מחתימת הפונקציה. `pub fn` בשורש ה-crate מוצעת; פונקציה בתוך מודול, או כזו שאינה `pub`, אינה.
- פונקציית `@table` או `@stream` לוקחת כלום, struct אחד של הקלטים שלה, את הקשר הקריאה שלה, או את הקלטים ואחריהם את הקשר הקריאה. שדה `Option` הוא קלט אופציונלי; כל שדה אחר נדרש. פקודה לוקחת את הפרמטרים שלה לפי ערך, לעולם לא בהשאלה.
- הקשר הקריאה הוא struct שאתם מצהירים עליו וקוראים לו `ReadContext`, עם השדות של [הקשר הקריאה](#read-context) שאתם קוראים. Provisa מכירה אותו לפי שמו ונותנת לו את ההקשר ש-serde עושה ממנו.
- שדה נקרא כפי ש-serde קורא לו: `rename`, `rename_all`, `skip`, `flatten` ו-`default` נקראים.
- `@table` מחזירה `Vec<T>` או `impl Iterator<Item = T>`. `@stream` מחזירה iterator; פריט שהוא `Result` מסיים את הזרם עם השגיאה שלו. `Result<T, E>` סופי הוא הדרך שבה פונקציה נכשלת.
- enum של וריאנטים יחידתיים הוא enum של שמותיהם. `DateTime` של chrono הוא חותמת זמן, `NaiveDate` תאריך, `Decimal` של rust_decimal מספר עשרוני ו-`Value` של serde_json הוא json.
- פונקציה אינה `async` ואינה גנרית.
- `@loader` מחזירה מפה מ-hash של כל מפתח אל שורות המפתח הזה, `HashMap<String, Vec<T>>` או `BTreeMap`. קריאה של הטבלה שאינה של join אינה נותנת מפתחות, ו-Provisa לוקחת את השורות של כל מפתח שהפונקציה עונה עליו.
- `@discover` נקראת ממקור קוד של Python בלבד.

החשבון המדורג ב-Rust:

=== "Doc comment"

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

לשונית ה-SDK רושמת את הפונקציה עם ה-crate `provisa-sdk`, תלות רגילה ב-`Cargo.toml` שלכם שאין לה תלויות משלה. רישום הוא macro שנקרא בשורש ה-crate ונוקב ב-`pub fn` בשורש ה-crate. Provisa קוראת אותו כתגיות שהוא מייצג:

| רישום | תגית |
|---|---|
| `table!(f)`, `stream!(f)` | `@table`, `@stream` |
| `command!(f)`, `query!(f)`, `columns!(f)` | `@command`, `@query`, `@columns` |
| `on_start!(f)`, `on_stop!(f)`, `health!(f)` | `@on-start`, `@on-stop`, `@health` |
| `change!(f, table = "t", key = ["k"], removed = "r", cursor = "c")` | `@change table=t`, `key=k`, `removed=r`, `cursor=c` |
| אפשרות `requires = "NAME"`, `secret = "NAME"` | `@requires NAME`, `@requires NAME:secret` |
| אפשרות פקודה `insert = "t"`, `update = "t"`, `delete = "t"` | `@insert t`, `@update t`, `@delete t` |
| אפשרות טבלה `loader = true`, `loader = N` | `@loader`, `@loader N` |

- Provisa מכירה רישום לפי הנתיב שלו: `provisa_sdk::table!`, השם ש-`Cargo.toml` שלכם נותן לתלות (`p = { package = "provisa-sdk", ... }` הופך אותו ל-`p::table!`), `use provisa_sdk as p;` בשורש, או שם ש-`use provisa_sdk::{table}` או `use provisa_sdk::*` בשורש מביאים פנימה. `use` של מודול עצמו אינו נעקב.
- המהדר בודק את החתימה של פונקציית `table!`, `stream!`, `columns!`, `on_start!`, `on_stop!` או `health!` מול כללי התגית שלה, ושכל אפשרות היא כזו שהרישום שלה לוקח. ה-`ReadContext` שלכם הוא הטיפוס שלכם, ולכן Provisa בודקת שפונקציית קריאה לוקחת אותו אחרי הקלטים שלה כשהיא קוראת את הקוד. פונקציית פקודה, שאילתה או שינוי יכולה לקבל כל פרמטרים, ולכן Provisa בודקת אותן כשהיא קוראת את הקוד.
- הערך של כל אפשרות הוא ליטרל. רישום שנוקב בכל דבר חוץ מפונקציה בשמה, אפשרות שאינה ליטרל, ו-macro של SDK שנקרא בתוך מודול או פונקציה נדחים, תוך ציון כל אחד.
- הכינויים `Rows<T>`, `Batch<T>` ו-`Results<T>` הם `Vec<T>`, ו-`Stream<T>` הוא `Box<dyn Iterator<Item = T>>`. כינויי העמודות `Text`, `BigInt`, `Double` ו-`Boolean` הם `String`, `i64`, `f64` ו-`bool`.
- ל-SDK אין `TableRef` או `ReadContext`: המארח מפענח כל ארגומנט ואת הקשר הקריאה עם serde, ול-SDK אין תלות ב-serde. הצהירו על טיפוס `TableRef` גנרי משלכם ועל `ReadContext` משלכם, כמו מקור של הערות תיעוד; Provisa מכירה כל אחד לפי שמו.

## פריסה {: #deployment }

### מצב dev ו-workers {: #workers }

כברירת מחדל מקור רץ על שרת Provisa; זה מצב dev.

- הקוד שלכם רץ בתהליך worker משלו, אחד לכל מקור וגרסה של הקוד שלו בכל תהליך Provisa, שמתחיל בקריאה הראשונה שלו.
- worker שקורס מכשיל את הקריאות שבדרך, ונוקב במקור ובפונקציה. הקריאה הבאה מתחילה חדש.
- קריאה מבוטלת כשהמועד של הבקשה שלה חולף. ה-worker מקבל הוראה לעצור אותה, והבקשה הממתינה משתחררת מיד.

### קריאת טבלה {: #reading-a-table }

האופן שבו קריאה מגיעה לפונקציה שלכם תלוי במה שהיא קוראת עוד:

- **קריאה של טבלאות של מקור קוד אחד בלבד** הולכת ישר לפונקציה שלכם. דבר אינו מונח. Provisa קוראת לה עם הקלטים של הקריאה והקשר הקריאה שלה, ומחילה את ההצהרה כולה על השורות שהיא מחזירה.
- **קריאה שמצרפת טבלאות אחרות** שייכת למנוע הפדרציה. טבלה של מקור במצב dev מונחת עבורו. הפונקציה שלכם מקבלת את הקלטים של הקריאה והקשר ריק, ומחזירה את הטבלה כולה עבורם, שנשמרת תחת הקלטים האלה למשך ה-cache TTL של הטבלה.
- **טבלה של מקור בנוי** ב-join כזה נקראת חיה מהמארח המרוחק שלה, שהמנוע מחבר כקטלוג Postgres. המארח נותן לפונקציה שלכם את הקשר הקריאה של החלק בהצהרה שהמנוע שולח אליו. במקום זאת היא מונחתת כשהמקור שלה משוכפל או נתון ל-floor, כשהטבלה נשמרת לצמיתות, כשהיא מצהירה על landing TTL גדול מ-0, או במנוע שאינו יכול לחבר מארח.

כך או כך, נראות, מסכות וחוקי שורה חלים על השורות, כמו בכל טבלה. אתם מעבירים ארגומנטים כמו שמעבירים כל פרמטר של טבלה: תנאי `_nf_` ב-SQL, ארגומנטים של שדות ב-GraphQL.

בכל מקרה, נראות, מסכות וחוקי שורה חלים על השורות, כמו בכל טבלה. מעבירים ארגומנטים כמו כל פרמטר של טבלה: תנאי `_nf_` ב-SQL, ארגומנטים של שדות ב-GraphQL.

### הרצה על שרת מרוחק {: #running-on-a-remote-host }

**בניית האימג'.**

- שמרו קודם את המקור במצב dev, כדי שהקוד שלו ייקרא ויקובע.
- תחת **Remote host** בטופס שלו, בחרו את הארכיטקטורה (Linux x86-64 או ARM64) ולאן האימג' הולך: אחד ממאגרי הקונטיינרים של הארגון שלכם (**Admin → Container registries**), או הורדה.
- Provisa מרכיבה את האימג' בעצמה, על בסיס מינימלי, בלי daemon של Docker: הקוד ב-hash המקובע שלו, התלויות שלו מותקנות לפלטפורמה הזו מה-lockfile שלו דרך מאגרי החבילות שלכם, סביבת הריצה המקובעת ותוכנית השרת המרוחק. שום דבר באימג' לא רץ בזמן שהוא נבנה.
- התג של האימג' נושא את hash הקוד ואת גרסת Provisa, והתוויות שלו נוקבות בסביבת הריצה, ב-hash הקוד ובייצואים.

**הרצה.** הטופס מציג שירות compose עבור האימג'. טענו קודם אימג' שהורד עם `docker load -i <file>`. הקונטיינר מאזין על 7443 ושומר את הזהות שלו על ה-volume שלו. את פורט השרת בוחרים עם `PROVISA_HOST_PORT`; השירות לא יעלה בלעדיו.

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

בהפעלה הראשונה הקונטיינר מדפיס ביומן שלו שורה שמתחילה ב-`pairing code:`.

**הזיכרון והדיסק שלו.** הקונטיינר עונה על כל הצהרה עם DuckDB משובץ, המוגבל בשלוש הגדרות: `codesource.duckdb_memory_mb`, `codesource.duckdb_threads` ו-`codesource.duckdb_spill_cap_mb`. Provisa נותנת אותן לקונטיינר כשהוא מתחבר ועם כל קריאה, והקונטיינר שומר את האחרונות בנפח המצב שלו, כך שהוא מוגבל שוב אחרי הפעלה מחדש. הצהרה שזקוקה ליותר זיכרון שופכת לנפח ה-spill. התקרה מתקיימת רק כשאתם מגדירים את הנפח הזה לפיה עם המכסה של הפלטפורמה שלכם. הצהרה שממלאת את הנפח נדחית, והדחייה נוקבת ב-`codesource.duckdb_spill_cap_mb`. מקור במצב dev מריץ את ההצהרות שלו ב-DuckDB של Provisa עצמה, תחת אותם זיכרון ו-threads, ושופך לספריית הנתונים ללא גבול.

**חיבור.**

- בטופס, הזינו את המארח שדרכו Provisa מגיעה לקונטיינר, את הפורט שפרסמתם ואת קוד ההתאמה. ברשת Docker משותפת או ב-Kubernetes, הזינו את שם הקונטיינר או ה-Service ואת 7443, בלי לפרסם דבר.
- Provisa מתאימה את עצמה לקונטיינר דרך TLS הדדי. הקוד משמש פעם אחת; מאותו רגע כל צד מקבל רק את השני.
- Provisa בודקת שהקונטיינר מריץ את הקוד של המקור ומציע את הייצוא שלו, ואז מעבירה את המקור למצב built.
- כל תהליך Provisa מחזיק 8 חיבורים משלו למארח, אחד לכל קריאה שהוא מריץ בו-זמנית, ומחייגת שוב אם המארח מפסיק לענות. כל עוד הוא אינו עונה, קריאות של טבלאות המקור נכשלות ונוקבות במארח.

**אם הקוד משתנה.**

- קונטיינר שחוזר עם קוד אחר נדחה עד ש-Steward בודק את הקוד ומקבע אותו מחדש מהטופס.
- כדי לשנות את הקוד עצמו, החזירו את המקור ל-dev, שמרו את הקוד החדש ובנו שוב.

### השירותים של Provisa {: #provisas-services }

הקוד שלכם יכול לייבא מודול אחד ש-Provisa מספקת תמיד בשרת: `provisa_services` ב-Python וב-Go, `@provisa/services` ב-Node.js, Bun ו-Deno. אין צורך להתקין דבר, והוא אינו נמצא באף registry של חבילות. מחוץ ל-Provisa הוא אינו קיים, ולכן הבדיקות שלכם מדמות אותו (mock).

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

ב-Go לקריאות יש אותם שמות, באות רישית (`ps.Cache.Set`, `ps.HTTP.Get`, `ps.LLM.BaseURL`, `ps.DQ.Dataset`, `ps.Log`, `ps.Audit`), וכל אחת מחזירה `error` אחרון. כל קריאה מלבד `ps.LLM.BaseURL` לוקחת `context.Context` תחילה: תנו לפונקציה שלכם `context.Context` מוביל והעבירו אותו הלאה, כי הוא מה שקושר את הקריאה לבקשה שהקוד שלכם משרת. ה-`go.mod` שלכם אינו צריך לנקוב במודול. כדי להדר מחוץ ל-Provisa, הפנו אותו ל-mock שלכם עם `replace provisa_services => ./mock`; בשרת המודול של Provisa תופס את מקומו.

| קריאה | מה היא עושה |
|---|---|
| `secrets.get(name)` | אחד מהסודות שהמקור הצהיר עליהם, נקרא עכשיו מהכספת. ראו [סודות](#secrets). |
| `settings.get(name, default)`, `settings.all()` | ההגדרות של המקור, מ-**Settings** בטופס שלו, ש-Steward יכול לשנות בלי לשנות את הקוד. הגדרה חסרה בלי ברירת מחדל זורקת שגיאה. |
| `cache.get(key, default)`, `cache.set(key, value, ttl)`, `cache.delete(key)` | המטמון של המקור עצמו, משותף לכל ה-workers שלו. ערך הוא כל מה ש-JSON יכול להחזיק, עד 1 MB, שנשמר `ttl` שניות או עד שמוחלף. |
| `vectors.upsert(items, model)`, `vectors.search(query, k, model)`, `vectors.embed(texts, model)`, `vectors.delete(ids)` | אוסף הווקטורים של המקור עצמו, לנתוני הייחוס שלו. לפריט יש `id` ו-`text` או `vector`; טקסט מוטמע על ידי אחד ממודלי הווקטורים של הארגון שלכם. הוא לא יכול לחפש בטבלאות שתחת ממשל, שהנתונים שלהן מגיעים לקוד רק כפרמטרים. |
| `http.get(url)`, `http.post(url, ...)` | בקשה ש-Provisa מבצעת עבור הקוד, דרך ה-proxy היוצא ורשויות האישורים של הפריסה. השרת חייב להיות ברשימת היציאה המותרת, וכל בקשה נרשמת במסלול הביקורת. |
| `llm.chat(model, messages)`, `llm.embeddings(model, input)`, `llm.base_url()` (`llm.baseUrl()` ב-JavaScript) | שירות ה-LLM של Provisa. ראו [קריאה למודל](#calling-a-model). |
| `dq.dataset(name)`, `dq.product(id)` | איכות הנתונים של מערך נתונים (`domain.table` או מזהה הטבלה שלו) או של מוצר נתונים, כפי שתחום המטא מציג אותה לתפקיד של הבקשה שהקוד שלכם משרת. עבור מערך נתונים: טבלאות הבדיקה הסורקות אותו, כל אחת עם התיאור, החוזה, מוצר הנתונים שאליו היא משויכת וההרצה האחרונה שלה (התוצאה, הזמן והבדיקות שנכשלו), וכן הפרופילים שלו עם ההרצה האחרונה של כל אחד. עבור מוצר: ההבטחות, הציפיות, בדיקות השותפים והבדיקות היתומות שלו. |
| `log(message, level, fields)`, `metric(name, value, kind, attributes)` | שורת יומן, ונקודת מדד בשם `code_source.<name>`, שמצורפות לבקשה שהקוד שלכם משרת. |

- קריאה שהשירות דוחה זורקת `ServiceError` שנוקבת בשם השירות ואומרת למה.
- השירותים עונים לקוד שרץ על שרת Provisa. על שרת מרוחק כל קריאה זורקת שגיאה.

#### סודות {: #secrets }

מפתח ל-API בתשלום שייך לכספת של הארגון שלכם, לא לקוד.

- תחת **Secrets** בטופס של המקור, בחרו את סודות הארגון שהקוד רשאי לקרוא. בקובץ תצורה, פרטו אותם ב-mapping של המקור:

    ```yaml
    mapping:
      secrets: [openrouter]
    ```

- שם לבדו הוא סוד הארגון בשם הזה. כדי לקרוא במקום זאת משתנה סביבה של הפריסה, תנו את ההפניה: `secrets: {openrouter: "${env:OPENROUTER_API_KEY}"}`.
- הרשימה מפנה לכספת ולעולם לא מעתיקה ערך, כך שתצורה שנוקבת בסוד שאיש עוד לא שמר עדיין נטענת.

הקוד שלכם קורא סוד עם `secrets.get(name)`, או ישירות מ-`$PROVISA_SERVICES/secrets/<name>`:

```python
import os, urllib.request
key = urllib.request.urlopen(f"{os.environ['PROVISA_SERVICES']}/secrets/openrouter").read().decode()
```

```typescript
const key = await (await fetch(`${process.env.PROVISA_SERVICES}/secrets/openrouter`)).text();
```

- `PROVISA_SERVICES` הוא משתנה הסביבה היחיד שהקוד שלכם מקבל. הבקשה עוברת דרך אותו proxy יציאה כמו שאר התעבורה שלו, וה-proxy עונה עליה בעצמו; שום חלק אחר של Provisa לא נגיש בדרך הזו.
- הכתובת נושאת אסימון שרק ה-worker של המקור הזה מחזיק. היא קוראת רק את השמות שהמקור מפרט, ומפסיקה לעבוד כשה-worker נעצר.
- כל קריאה מפענחת את הסוד בכספת באותו רגע, כך שסוד שהוחלף נכנס לתוקף בקריאה הבאה.
- שם שהמקור לא מפרט נדחה, וכך גם סוד שאי אפשר לפענח. הדחייה נוקבת בשם הסוד, לעולם לא בערך שלו.
- כל קריאה נרשמת במסלול הביקורת של הארגון עם המקור, השם והשעה. אף ערך לא נכתב לעולם ליומן.
- השרת שה-API נמצא עליו עדיין חייב להיות ברשימת היציאה המותרת.

#### קריאה למודל {: #calling-a-model }

הקוד שלכם יכול לקרוא למודל שפה דרך Provisa במקום להחזיק מפתח של ספק. `$PROVISA_SERVICES/llm/v1` הוא נקודת קצה תואמת OpenAI, כך שכל SDK של OpenAI עובד כשכתובת הבסיס שלו מופנית לשם. הכתובת היא האישור, ולכן המפתח שה-SDK מבקש יכול להיות כל טקסט.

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

- **לפי תפקיד.** כתבו מודל כ-`provisa:<role>` ותקבלו את המודל שהארגון שלכם מקצה לתפקיד הזה תחת **Admin → AI Models**; הוא עוקב אחרי הבחירה הזו כשמנהל משנה אותה. אפשר גם לנקוב במודל ישירות כשמוקצה לו תפקיד.
- **Embeddings.** `$PROVISA_SERVICES/llm/v1/embeddings` מקבל כל אחד ממודלי הווקטורים של הארגון שלכם.
- כל מודל אחר נדחה.
- הקריאה יוצאת דרך הספקים, נקודות הקצה והמפתחות של הארגון שלכם, ומה שהיא שולחת עובר קודם דרך כללי ההשחרה של Provisa.
- סטרימינג לא מוצע. שלחו `stream: false`, שזו ברירת המחדל.

## אמצעי הגנה {: #safeguards }

### ה-sandbox {: #the-sandbox }

- הקוד שלכם רץ בתהליך worker משלו, בתוך sandbox. הוא יכול לקרוא את הקוד המותקן שלו ושום דבר אחר בדיסק.
- הוא מגיע רק לשרתים שברשימת היציאה המותרת של הפריסה, דרך proxy ש-Provisa מריצה, ולעולם לא לפורטים של Provisa עצמה.
- שרת שלא יכול לספק את ה-sandbox מסרב להפעיל את ה-worker ונוקב במה שחסר; הקוד לעולם לא רץ בלי הגבלה. ב-Windows, מקורות קוד נדחים.
- על שרת מרוחק, מדיניות הרשת של הקונטיינר היא גבול היציאה של הקוד. רשימת היציאה המותרת של השרת חלה על מצב dev.

### דחיות {: #refusals }

כל אחד מהמקרים האלה נדחה, לפני שהקוד רץ כשהדבר אפשרי:

- תגית לא מוכרת או טיפוס ש-Provisa אינה יכולה למפות, כל הבעיות של פונקציה בבת אחת.
- קריאה שמשמיטה פרמטר נדרש.
- פונקציית `@table` או `@stream` שהפרמטרים שלה אינם `(inputs, context)`, והצהרת `@loader` שהיא אינה יכולה לקבל.
- כתיבה לטבלת קוד שאין לה פקודה קשורה, עדכון או מחיקה שלה בלי מפתח ראשי, ושתי פקודות שמתאימות לפעולה אחת בלי תגית ביניהן.
- חבילה עם תלויות ובלי lockfile.
- ספרייה בשרת מחוץ לאלה המותרות, או בשרת של ארגונים רבים.
- מארח מרוחק שמריץ קוד אחר מזה שהמקור מוצמד אליו.
- סוד שהמקור אינו מפרט, מודל שאינו מותר, קריאה לשירות שהשירות אינו עונה עליה.

### מדידה ותקרות {: #metering }

- כל קריאה למודל נרשמת עבור המקור, עם המודל, האסימונים שלו והעלות שלו לפי הרשומה של המודל ב-**Polly model prices**, ונכתבת למסלול הביקורת של הארגון.
- כדי להגביל כמה מקור מוציא, הגדירו **LLM monthly cap** בטופס שלו, בדולר. בקובץ תצורה זה נכנס ל-mapping:

    ```yaml
    mapping:
      llm: {cap_usd: 20}
    ```

- מקור עם תקרה יכול לקרוא רק למודלים שיש להם מחיר שם.
- ברגע שההוצאה שלו לחודש (UTC) מגיעה לתקרה, הקריאות שלו נדחות עד שהחודש מתחלף. קריאות שכבר רצות כשמגיעים לתקרה עדיין מסתיימות, כך שהחודש יכול להסתיים מעט מעל התקרה.

### ממשל על התוצאות {: #governance }

- השורות של הפונקציה נבדקות מול העמודות של הטבלה.
- נראות, מסכות וחוקי שורה חלים אז עבור כל קורא, כמו בכל טבלה.
- הקוד שלכם רואה את הנתונים של טבלה תחת ממשל רק כפרמטרים שקריאה מעבירה לו.

### מעקב {: #tracing }

- כל קריאה לקוד שלכם נעקבת כחלק מהבקשה שהפעילה אותה: הפונקציה, סוגה, כמה ארגומנטים קיבלה (לעולם לא הערכים שלהם), השורות וה-batches שהחזירה, משכה וה-CPU של ה-worker.
- כל קריאת שירות נעקבת באותו אופן.
- ברמת פירוט ה-trace הרגילה העובדות האלה נמצאות ב-span של הבקשה; ברמת debug כל קריאה היא span משלה.
- אם הקוד שלכם משתמש ב-OpenTelemetry, ה-spans שלו מצטרפים לאותו trace.

## מסמך עזר לשפות {: #language-reference }

מסמך העזר של כל שפה מפרט כל annotation, decorator, macro וטיפוס שה-resolvers שלה יכולים להשתמש בהם, עם דוגמה.

### מסמך עזר ל-Python {: #python-reference }

Resolver של Python הוא מודול שהפונקציות שלו נושאות תגיות docstring. אל תייבאו דבר של Provisa אלא אם אתם רוצים את הקשר הקריאה, `TableRef` או ה-SDK האופציונלי.

#### תגיות

כתבו כל תגית בשורה משלה בתוך ה-docstring של הפונקציה, או השתמשו ב-decorator של `provisa_sdk`, שמוסיף את אותה שורה ל-docstring עבורכם.

**`@table`**

הפונקציה מחזירה את שורות הטבלה כ-iterable כלשהו: רשימה, generator או async iterable. העמודות באות משדות טיפוס ההחזרה.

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

`@table` שהטבלה שלה נרשמת עם התגיות `a`, `b` ו-`c` (ראו [תגיות על טבלה](#table-tags)).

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

מסמנת פונקציית `@table` כ-batch loader. Provisa קוראת לה פעם אחת לכל אצווה של מפתחות join ומעבירה את המפתחות בהקשר הקריאה. עם `@loader N`, כל אצווה היא לכל היותר `N` מפתחות.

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

הפונקציה היא generator. כל שורה נמסרת כשהיא מופקת, במשטחים שמשרתים subscriptions.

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

הפונקציה רצה כמוטציה.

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

קושרת פקודה לסוג אחד של כתיבת SQL על `TABLE`. השתמשו כששתי פקודות מתאימות לאותה חתימת כתיבה ו-Provisa צריכה לדעת איזו היא איזו.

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

פקודה שסוגה `query`. משמשת ל-resolvers של קוד ולפקודות שמחזירות שורות.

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

המרת עמודות באצווה. כל פרמטר הוא עמודת קלט אחת — רשימת ערכים בסדר השורות — והפונקציה מחזירה אובייקט תוצאה אחד לכל שורת קלט.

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

מסמנת את הפונקציה ששומרת את הטבלה המונחת של code resolver עדכנית באופן מצטבר. כל ארגומנט הולך בשורת תגית משלו.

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

נקראת פעם אחת כשהקוד מתחיל. לוקחת כלום, או מיפוי של ערכי ההגדרה של המקור.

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

נקראת פעם אחת כשהקוד נעצר. לוקחת כלום.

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

מחזירה את מצב הקוד כטקסט. נקראת מעת לעת כדי לבדוק את ה-worker.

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

מצהירה על ערך הגדרה שהקוד צריך. מי שמוסיף את המקור ממלא אותו. הערימו אחת לכל ערך. עם `:secret`, הערך מטופל כאישור ואינו מוצג לעולם בממשק.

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

פונקציה בודדת שערך ההחזרה שלה — `provisa_services.Discovered` — מייצר טבלאות, שאילתות ופקודות בזמן קריאה. הפריטים שנוצרו חולקים פונקציית handler אחת לכל סוג.

ל-SDK אין decorator של `@discover`: כתבו אותה ב-docstring. `@discover` זמינה ב-Python בלבד.

```python
from provisa_services import Discovered


def discover_feeds() -> Discovered:
    """@discover"""
    ...
```

#### טיפוסי פרמטרים

| פרמטר | טיפוס | הערות |
|---|---|---|
| קלטים | Dataclass, `TypedDict`, `NamedTuple`, מודל Pydantic, או כל מחלקה עם שדות מוערכי טיפוס | כל שדה הוא פרמטר של טבלה. שדה בלי ברירת מחדל הוא חובה. |
| הקשר קריאה | `provisa_services.ReadContext` | נושא `filters`, `order_by`, `limit`, `columns` ו-`keys`. |
| ארגומנט טבלה | `provisa_services.TableRef[Row]` | ל-`@command` ול-`@query` בלבד. שדות טיפוס השורה מצהירים על עמודות הקלט. |

#### טיפוסי עמודות

| טיפוס Python | טיפוס עמודה |
|---|---|
| `str` | text |
| `int` | bigint |
| `float` | double |
| `decimal.Decimal` | numeric |
| `datetime.datetime` | timestamp |
| `datetime.date` | date |
| `bool` | boolean |
| `Any` (שדה בודד בלבד) | json |

#### כינויי טיפוס לתוצאות

אלה מ-`provisa_sdk`; כל אחד הוא כינוי של המקבילה הסטנדרטית שלו ב-Python.

| כינוי | מתרחב ל | שימוש |
|---|---|---|
| `Rows[R]` | `Iterable[R]` | טיפוס החזרה של `@table` |
| `AsyncRows[R]` | `AsyncIterable[R]` | טיפוס החזרה אסינכרוני של `@table` |
| `Stream[R]` | `Iterator[R]` | טיפוס החזרה של `@stream` |
| `AsyncStream[R]` | `AsyncIterator[R]` | טיפוס החזרה אסינכרוני של `@stream` |
| `Batch[T]` | `list[T]` | טיפוס פרמטר של `@columns` |
| `Results[R]` | `list[R]` | טיפוס החזרה של `@columns` |

---

### מסמך עזר ל-Node {: #node-reference }

Resolver של Node הוא bundle של TypeScript. תגיות הולכות בהערות JSDoc; הטיפוסים באים מ-TypeScript. חבילת `@provisa/sdk` האופציונלית עוטפת כל פונקציה בטיפוס ממותג, כך שבודק הטיפוסים שלכם יכול להחזיק אותה בכללי התגית שלה לפני ש-Provisa קוראת את הקוד.

#### תגיות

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

`{ loader: 50 }` הוא `@loader 50`.

**`@stream`**

הפונקציה היא async generator.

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

כתבו כל שורה בהערת ה-JSDoc. אין עטיפת SDK.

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

הפונקציה לוקחת כלום, או את ערכי ההגדרה: הערכים ש-`@requires` שלה נוקבות בהם.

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

Node קוראת כל תגית ש-Python קוראת מלבד `@discover`, שנקראת ממקור קוד של Python בלבד.

#### טיפוסי פרמטרים

| פרמטר | טיפוס | הערות |
|---|---|---|
| קלטים | כל interface או כינוי טיפוס של TypeScript | כל מאפיין הוא פרמטר של טבלה. מאפיין אופציונלי (`?`) או כזה עם ברירת מחדל אפשר להשמיט. |
| הקשר קריאה | `ReadContext` מ-`@provisa/services` | נושא `filters`, `order_by`, `limit`, `columns` ו-`keys`. |
| ארגומנט טבלה | `TableRef<Row>` מ-`@provisa/services` | ל-`@command` ול-`@query` בלבד. |

#### כינויי טיפוסי עמודות

אלה מ-`@provisa/sdk`; כל אחד הוא כינוי של המקבילה שלו ב-TypeScript.

| כינוי | טיפוס TypeScript | טיפוס עמודה |
|---|---|---|
| `Text` | `string` | text |
| `Double` | `number` | double |
| `BigInt` | `bigint` | bigint |
| `Boolean` | `boolean` | boolean |
| `Timestamp` | `Date` | timestamp |
| `Json` | `unknown` | json |

#### כינויי טיפוס לתוצאות

| כינוי | מתרחב ל | שימוש |
|---|---|---|
| `Rows<R>` | `Iterable<R>` | טיפוס החזרה של `@table` |
| `AsyncRows<R>` | `AsyncIterable<R>` | טיפוס החזרה אסינכרוני של `@table` |
| `Batch<T>` | `T[]` | טיפוס פרמטר של `@columns` |

---

### מסמך עזר ל-Go {: #go-reference }

Resolver של Go הוא חבילה. תגיות הולכות בהערת התיעוד; הטיפוסים באים מחתימת הפונקציה. פונקציות ברמה העליונה שמיוצאות מוצעות; מתודות ופונקציות שאינן מיוצאות אינן. מודול `provisa.dev/sdk/go` האופציונלי רושם פונקציות עם התגיות שלהן כדי שהמהדר יוכל לבדוק חתימות בזמן הבנייה.

פונקציה שלוקחת `provisa_services.ReadContext` (או `provisa.ReadContext` של ה-SDK) אחרי ה-struct של הקלטים שלה מקבלת את הקשר הקריאה. Go אינה מציעה `@discover`.

#### תגיות

**`@table`**

פונקציית `@table` לוקחת תחילה `context.Context` אופציונלי, ואז את ה-struct של הקלטים שלה ואת הקשר הקריאה שלה, כל אחד מושמט או לא; היא מחזירה `[]T`, `([]T, error)`, `iter.Seq[T]` או `iter.Seq2[T, error]`.

=== "Doc comment"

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

`@table` שהטבלה שלה נרשמת עם התגיות `a`, `b` ו-`c` (ראו [תגיות על טבלה](#table-tags)).

=== "Doc comment"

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

`@loader` היא `@table` שלוקחת את הקשר הקריאה, ש-`Keys` שלו הם מפתחות ה-join, ה-hash של כל מפתח אל הקלטים שלו. היא מחזירה `map[string][]T`, כל hash אל שורות המפתח הזה. עם `@loader N`, כל אצווה היא לכל היותר `N` מפתחות.

=== "Doc comment"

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

פונקציית `@stream` מחזירה `iter.Seq2[T, error]`. פריט שהופק עם שגיאה שאינה nil מסיים את הזרם.

=== "Doc comment"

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

=== "Doc comment"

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

`@update` ו-`@delete` נכתבות באותו אופן, עם `provisa.Update` ו-`provisa.Delete`.

=== "Doc comment"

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

=== "Doc comment"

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

=== "Doc comment"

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

=== "Doc comment"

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

=== "Doc comment"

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

=== "Doc comment"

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

=== "Doc comment"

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

=== "Doc comment"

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

אינה מוצעת ל-Go: `@discover` נקראת ממקור קוד של Python בלבד, ופונקציית Go שמסומנת בה נדחית בשמה.

#### מתן שמות לשדות

שדות נקראים כפי ש-`encoding/json` קורא להם: תגית ה-`json` של ה-struct, או שם שדה ה-Go כשאין כזו. טיפוס `string` עם קבועים בעלי שם הוא enum של הערכים האלה. `time.Time` הוא חותמת זמן.

#### כינויי טיפוסי עמודות

אלה מ-`provisa.dev/sdk/go`.

| כינוי | טיפוס Go | טיפוס עמודה |
|---|---|---|
| `Text` | `string` | text |
| `BigInt` | `int64` | bigint |
| `Double` | `float64` | double |
| `Boolean` | `bool` | boolean |
| `Timestamp` | `time.Time` | timestamp |
| `Json` | `any` | json |

#### טיפוסים מיוחדים

`provisa.NoInputs` מייצג את `I` כשפונקציית `Table` או `Stream` אינה לוקחת struct קלטים. `provisa_services.ReadContext`, או `provisa.ReadContext` בכתיב של SDK, הוא הקשר הקריאה. `provisa.TableRef[Row]` הוא הטיפוס לארגומנט טבלה מנוהלת; מקור של הערות תיעוד מצהיר במקום זאת על טיפוס `TableRef` גנרי משלו, ש-Provisa מכירה גם הוא לפי שם.

---

### מסמך עזר ל-Rust {: #rust-reference }

Resolver של Rust הוא crate של ספרייה. תגיות הולכות בהערות תיעוד `///`; הטיפוסים באים מחתימת הפונקציה. רק פריטי `pub fn` בשורש ה-crate מוצעים. ה-crate האופציונלי `provisa-sdk` רושם פונקציות עם התגיות שלהן כקבועי זמן הידור, והמהדר מחזיק כל פונקציה בצורת התגית שלה.

פונקציות Rust אינן `async` ואינן גנריות. Rust קוראת כל תגית ש-Python קוראת מלבד `@discover`, שנקראת ממקור קוד של Python בלבד.

#### תגיות

כתבו כל תגית בשורה משלה בהערת התיעוד של הפונקציה, או רשמו את הפונקציה עם macro של SDK בשורש ה-crate.

**`@table`**

הפונקציה מחזירה את שורות הטבלה: `Vec<T>`, `impl Iterator<Item = T>`, או כל אחד מהם בתוך `Result`. היא לוקחת כלום, את struct הקלטים שלה, את הקשר הקריאה שלה, או את struct הקלטים ואז את הקשר הקריאה.

=== "Doc comment"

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

מסמנת פונקציית `@table` כ-batch loader. Provisa קוראת לה פעם אחת לכל אצווה של מפתחות join ומעבירה את המפתחות ב-`keys` של הקשר הקריאה, ה-hash של כל מפתח אל המפתח. עם `@loader N`, כל אצווה היא לכל היותר `N` מפתחות.

loader של Rust מחזיר מפה מ-hash של כל מפתח אל שורות המפתח הזה, `HashMap<String, Vec<T>>` או `BTreeMap`. קריאה של הטבלה שאינה של join אינה נותנת מפתחות; הפונקציה עונה על הקלטים שלה תחת מפתח כלשהו, ו-Provisa לוקחת את השורות של כל מפתח.

=== "Doc comment"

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

הפונקציה מחזירה iterator, וכל שורה נמסרת כשהיא מופקת, במשטחים שמשרתים subscriptions. פריט של `Result<T, E>` מסיים את הזרם עם השגיאה שלו. היא לוקחת את מה ש-`@table` לוקחת.

=== "Doc comment"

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

פקודה לוקחת את הפרמטרים שלה לפי ערך, כל אחד מפוענח עם serde. `Result` סופי הוא הדרך שבה היא נכשלת.

=== "Doc comment"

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

קושרת `@command` לטבלה של הקוד כהוספה, עדכון או מחיקה של הטבלה הזו.

=== "Doc comment"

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

פקודה שסוגה שאילתה. פרמטר מטיפוס `TableRef<Row>` לוקח טבלה מנוהלת, ועמודותיה הן השדות של `Row`. הצהירו על `TableRef` ב-crate שלכם; Provisa מכירה אותו לפי שמו.

=== "Doc comment"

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

המרת עמודות באצווה: כל פרמטר הוא ערכי עמודת קלט אחת, `Vec`, והתוצאה מחזיקה שורה אחת לכל שורת קלט.

=== "Doc comment"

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

הפונקציה ששומרת את הטבלה המונחת `T` עדכנית, כשהיא מקבלת את הסמן של הריצה האחרונה שלה. כל ארגומנט הולך בשורת `@change` משלו.

=== "Doc comment"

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

נקראת פעם אחת כשהקוד מתחיל, עם כלום או עם ערכי ההגדרה כמפה אחת משם לערך.

=== "Doc comment"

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

נקראת פעם אחת כשהקוד נעצר. היא לוקחת כלום.

=== "Doc comment"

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

מחזירה את מצב הקוד כטקסט. `ok` או `healthy` פירושו תקין; כל טקסט אחר אומר מה לא בסדר.

=== "Doc comment"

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

מצהירה על ערך הגדרה שהקוד צריך, או על סוד. ב-SDK, `requires` ו-`secret` הן אפשרויות של כל רישום מלבד `on_stop!` ו-`health!`.

=== "Doc comment"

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

#### טיפוסי פרמטרים

| פרמטר | טיפוס | הערות |
|---|---|---|
| קלטים | struct שגוזר `Deserialize` | ל-`@table` ול-`@stream`. כל שדה הוא פרמטר של טבלה; שדה `Option` הוא אופציונלי. |
| הקשר קריאה | struct שהקוד מצהיר עליו וקורא לו `ReadContext` | ל-`@table` ול-`@stream`, אחרי הקלטים. הצהירו על השדות של `filters`, `order_by`, `limit`, `columns` ו-`keys` שאתם קוראים. |
| ארגומנט טבלה | struct גנרי שהקוד מצהיר עליו וקורא לו `TableRef<Row>` | ל-`@command` ול-`@query` בלבד. שדות טיפוס השורה מצהירים על עמודות הקלט. |
| פרמטר פקודה | כל טיפוס ש-serde מפענח, נלקח לפי ערך | לעולם לא בהשאלה. |

#### מתן שמות לשדות

שדות נקראים כפי ש-serde קורא להם: `rename`, `rename_all`, `skip`, `flatten` ו-`default` נקראים כולם. enum של וריאנטים יחידתיים הופך ל-enum של שמות הווריאנטים שלו (או ערכי ה-`rename` שלהם).

#### כינויי טיפוסי עמודות

אלה מ-`provisa-sdk`.

| כינוי | טיפוס Rust | טיפוס עמודה |
|---|---|---|
| `Text` | `String` | text |
| `BigInt` | `i64` | bigint |
| `Double` | `f64` | double |
| `Boolean` | `bool` | boolean |

לעמודות timestamp, date, numeric ו-json: השתמשו ישירות ב-`chrono::DateTime`, `chrono::NaiveDate`, `rust_decimal::Decimal` ו-`serde_json::Value`.

#### כינויי טיפוס לתוצאות ולזרמים

| כינוי | מתרחב ל | שימוש |
|---|---|---|
| `Rows<T>` | `Vec<T>` | טיפוס החזרה של `@table` |
| `Stream<T>` | `Box<dyn Iterator<Item = T>>` | טיפוס החזרה של `@stream` |
| `Batch<T>` | `Vec<T>` | טיפוס פרמטר של `@columns` |
| `Results<T>` | `Vec<T>` | טיפוס החזרה של `@columns` |

ל-SDK אין תלות ב-serde, ולכן הוא אינו מצהיר לא על `TableRef` ולא על `ReadContext`. הצהירו על כל אחד ב-crate שלכם; Provisa מכירה אותם לפי שם.

---

### מסמך עזר ל-Spark {: #spark-reference }

למקור Spark אין סקריפט. הוא חיבור לאשכול, ומה שהאשכול מחזיק מוגש מהקטלוג שלו. לוגיקה שהאשכול אינו מחזיק היא מקור קוד רגיל של Python: הפונקציות שלו פותחות session של מקור Spark לפי שם המקור ורצות על האשכול של אותו מקור.

מקור הקוד של Python צריך את לקוח Spark Connect בין התלויות שלו: `pyspark-client`, בגרסת ה-Spark של האשכול. PyPI נושא אותו כ-sdist בלבד, ומקור קוד מתקין wheels בלבד, ולכן שלחו את ה-wheel שלו עם הקוד, נקוב לפי נתיב ו-hash ב-`requirements.txt` של הקוד, או הגישו את ה-wheel מאינדקס החבילות של הארגון. ה-worker מגיע לאשכול דרך ה-proxy של היציאה שלו, ולכן המארח של האשכול חייב להיות ברשימת ההיתר של היציאה ([ארגז החול](#the-sandbox)), כמו כל כתובת שהקוד קורא לה.

#### פתיחת session

`provisa_services.spark.session(name)` מחזירה `SparkSession` על האשכול של מקור ה-Spark `name`: האשכול של המקור עצמו, או אשכול ה-Spark ברירת המחדל של הארגון כשהמקור אינו נוקב באחד, עם האישור השמור שלו. Provisa רושמת כל session שנפתח ביומן הביקורת של הארגון.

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

#### טבלאות מנוהלות באשכול

`@query` יכולה לקחת טבלאות מנוהלות של Provisa כפרמטרי `TableRef`. `provisa_services.spark.dataframe(session, table)` קוראת את הטבלה דרך Arrow Flight SQL בתור התפקיד הקורא ומוסרת את שורותיה ל-session כ-`DataFrame`, כך שהאשכול רואה רק את השורות והעמודות שהתפקיד הזה רשאי לקרוא.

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

#### קריאות

| קריאה | מה היא נותנת לכם |
|---|---|
| `provisa_services.spark.session(name)` | `SparkSession` על האשכול של מקור ה-Spark `name`, עם האישור השמור שלו. |
| `provisa_services.spark.dataframe(session, table)` | ארגומנט `TableRef` מנוהל כ-`DataFrame` על ה-session הזה, שנקרא דרך Arrow Flight SQL בתור התפקיד הקורא. |

#### טיפוסי עמודות

חלים אותם מיפויי טיפוסי Python כמו בכל resolver של Python. ראו את טבלת טיפוסי העמודות ב-[מסמך העזר ל-Python](#python-reference).

