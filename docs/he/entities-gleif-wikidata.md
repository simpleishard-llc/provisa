# דוגמה מעשית: GLEIF ו-Wikidata {: #worked-example-gleif-and-wikidata }

ב-CRM שלכם כתוב "Nike, Inc.". ב-GLEIF, המרשם הציבורי של Legal Entity Identifiers, כתוב "NIKE, INC." והוא יודע אילו חברות בבעלותה. ב-Wikidata כתוב "Nike" והיא יודעת את המדינה שלה. הדף הזה מביא את שלושתם לישות אחת, `company`.

GLEIF ו-Wikidata לא צריכים התקנה מיוחדת. כל אחד הוא מקור רשום עם טבלאות רגילות, מנוהלות ומרועננות כמו שאר המודל שלכם. מה שהופך אותם לנתוני ייחוס הוא האופן שבו אתם מעגנים את העמודות שלהם: LEI ב-CRM שלכם ואותו LEI ב-GLEIF הם חברה אחת.

הוסיפו את הבלוקים שלמטה ל-`config.yaml` שלכם, תוך מיזוג הרשומות של קטע שמופיע יותר מפעם אחת, או עשו את אותן בחירות [בממשק](#the-same-setup-in-the-ui). [פענוח ישויות ונתוני אב](entity-resolution.md) מסביר איך רשומות מותאמות ואילו טבלאות Provisa בונה. [אונטולוגיה](ontology.md#closed-entities-and-canonical-sources) מתארת כל הגדרה.

## להתחיל עם הטבלה שלכם {: #start-with-your-own-table }

ב-CRM יש שורה אחת לכל לקוח, ומחלקת המכירות רשמה LEI לחלק מהם.

```yaml
naming:
  use_domains: true
domains:
- id: crm
- id: reference
  description: Reference data from outside the company
sources:
- id: crm
  type: postgresql
  host: crm-db.example.com
  port: 5432
  database: crm
  username: provisa_reader
  password: ${env:CRM_PASSWORD}
tables:
- source_id: crm
  domain_id: crm
  schema: public
  table: customers
  class_term: customer
  columns:
  - { name: customer_id, data_type: integer, is_primary_key: true, visible_to: [org_admin] }
  - { name: customer_name, data_type: varchar, visible_to: [org_admin] }
  - { name: lei, data_type: varchar, visible_to: [org_admin] }
```

## להוסיף את GLEIF {: #add-gleif }

GLEIF מפרסם את המרשם שלו כ[קובצי Golden Copy](https://www.gleif.org/en/lei-data/gleif-golden-copy/download-the-golden-copy). הורידו שניים מהם כ-CSV. רמה 1 (רשומות LEI) אומרת מי כל ישות, ורמה 2 (רשומות קשרים) אומרת מי הבעלים של מי.

הקבצים רחבים ובשמות העמודות שלהם יש נקודות, ולכן צמצמו אותם קודם. DuckDB עושה זאת בשתי הצהרות:

```sql
COPY (
  SELECT "LEI" AS lei,
         "Entity.LegalName" AS legal_name,
         "Entity.HeadquartersAddress.Country" AS headquarters_country,
         "Entity.EntityStatus" AS entity_status
  FROM read_csv('lei2-golden-copy.csv', all_varchar = true)
) TO '/data/gleif/gleif_entities.csv' (HEADER);

COPY (
  SELECT "Relationship.StartNode.NodeID" AS child_lei,
         "Relationship.EndNode.NodeID" AS parent_lei
  FROM read_csv('rr-golden-copy.csv', all_varchar = true)
  WHERE "Relationship.RelationshipType" = 'IS_DIRECTLY_CONSOLIDATED_BY'
    AND "Relationship.RelationshipStatus" = 'ACTIVE'
) TO '/data/gleif/gleif_parents.csv' (HEADER);
```

שמרו רק את חברות האם הישירות. GLEIF מדווח גם על חברת האם העליונה של כל ישות, וטעינת שתיהן הייתה מציירת קשת שנייה שעוקפת כל חברה שבדרך.

כל LEI שאתם טוענים הופך לשורה של הישות `company`. במרשם כולו יש מיליונים, ולכן הוסיפו `WHERE` להצהרה הראשונה אם אתם צריכים רק כמה מדינות. רשומת בעלות שאת חברת האם שלה השארתם בחוץ לא מציירת קשת.

רשמו את התיקייה כמקור `files`, עם טבלה לכל קובץ:

```yaml
sources:
- id: gleif
  type: files
  path: /data/gleif
  replicate: 0
  cache_ttl: 86400
tables:
- source_id: gleif
  domain_id: reference
  schema: gleif
  table: gleif_entities
  class_term: gleif entity
  columns:
  - { name: lei, data_type: varchar, is_primary_key: true, visible_to: [org_admin] }
  - { name: legal_name, data_type: varchar, visible_to: [org_admin] }
  - { name: headquarters_country, data_type: varchar, visible_to: [org_admin] }
  - { name: entity_status, data_type: varchar, visible_to: [org_admin] }
- source_id: gleif
  domain_id: reference
  schema: gleif
  table: gleif_parents
  class_term: gleif parent
  columns:
  - { name: child_lei, data_type: varchar, is_primary_key: true, visible_to: [org_admin] }
  - { name: parent_lei, data_type: varchar, visible_to: [org_admin] }
relationships:
- id: gleif-parent
  alias: CHILD_OF
  relation_kind: hierarchical
  relation_kind_confirmed: true
  cardinality: many-to-one
  source_table_id: gleif_parents
  source_column: parent_lei
  target_table_id: gleif_entities
  target_column: lei
```

סוג הקשר חשוב. `hierarchical` אומר שהשורה שמפנים אליה היא ההורה, וזה מה שהופך בהמשך כל רשומת בעלות לקשת בין שתי חברות.

## להוסיף את Wikidata {: #add-wikidata }

Wikidata היא מקור SPARQL שנקודת הקצה שלו ציבורית ולא דורשת אישורים. כאן מספיקות שתי טבלאות: החברות הנסחרות שיש להן LEI, והמדינות שהן נמצאות בהן.

```yaml
sources:
- id: wikidata
  type: sparql
  host: https://query.wikidata.org/sparql
  federation_hints: { brand: wikidata }
  replicate: 0
  cache_ttl: 86400
tables:
- source_id: wikidata
  domain_id: reference
  schema: sparql
  table: wikidata_companies
  class_term: wikidata company
  query_template: |
    PREFIX wdt: <http://www.wikidata.org/prop/direct/>
    PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
    SELECT (STRAFTER(STR(?c), "/entity/") AS ?qid) (MIN(?label) AS ?name)
           (MIN(?code) AS ?lei) (MIN(?in) AS ?country_qid)
    WHERE {
      ?c wdt:P414 ?exchange ; wdt:P1278 ?code ; wdt:P17 ?country ; rdfs:label ?label .
      FILTER(LANG(?label) IN ("en", "mul"))
      BIND(STRAFTER(STR(?country), "/entity/") AS ?in)
    }
    GROUP BY ?c
  columns:
  - { name: qid, data_type: text, is_primary_key: true, visible_to: [org_admin] }
  - { name: name, data_type: text, visible_to: [org_admin] }
  - { name: lei, data_type: text, visible_to: [org_admin] }
  - { name: country_qid, data_type: text, visible_to: [org_admin] }
- source_id: wikidata
  domain_id: reference
  schema: sparql
  table: wikidata_countries
  class_term: country
  query_template: |
    PREFIX wdt: <http://www.wikidata.org/prop/direct/>
    PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
    SELECT (STRAFTER(STR(?c), "/entity/") AS ?qid) (MIN(?label) AS ?name)
           (MIN(?code) AS ?iso_alpha2)
    WHERE {
      ?c wdt:P297 ?code ; rdfs:label ?label .
      FILTER(LANG(?label) IN ("en", "mul"))
    }
    GROUP BY ?c
  columns:
  - { name: qid, data_type: text, is_primary_key: true, visible_to: [org_admin] }
  - { name: name, data_type: text, visible_to: [org_admin] }
  - { name: iso_alpha2, data_type: text, visible_to: [org_admin] }
relationships:
- id: wikidata-company-country
  alias: BASED_IN
  relation_kind: related
  relation_kind_confirmed: true
  cardinality: many-to-one
  source_table_id: wikidata_companies
  source_column: country_qid
  target_table_id: wikidata_countries
  target_column: qid
```

בשאילתה הראשונה, `P414` היא הבורסה, `P1278` ה-LEI ו-`P17` המדינה. הבורסה נמצאת שם כדי לשמור על שאילתה קטנה: בקשה לכל פריט עם LEI עוברת את המגבלה של 60 שניות בנקודת הקצה הציבורית. `GROUP BY` מחזיר כל חברה פעם אחת, לא משנה כמה תוויות או רישומים יש לה.

למה לקחת את הבעלות מ-GLEIF, אם גם ב-Wikidata יש מאפיין של ארגון אם (`P749`)? מתנדבים עורכים אותו, ויש פריטים שנוקבים בעצמם או זה בזה כהורה. Provisa דוחה היררכיה שיש בה לולאה, ונוקבת ברשומות שבתוכה.

## ליצור את הישות company {: #make-the-company-entity }

עכשיו אמרו מה משמעות העמודות. המונח `company` נושא את הישות, והמונחים של שלוש הטבלאות הם כל אחד סוג של חברה.

```yaml
glossary_terms:
- name: company
  definition: A legal entity, whichever system records it.
  domains: [crm, reference]
  approve: true
  edges:
  - { to: company, rel_type: PART_OF }
  - { to: country, rel_type: RELATED_TO }
  entity:
    groundings:
    - { table: customers, column: customer_name, role: name, term: customer }
    - { table: customers, column: lei, role: identifier, key_space: lei, term: customer lei }
    - { table: gleif_entities, column: lei, role: identifier, key_space: lei, term: gleif entity }
    - { table: gleif_entities, column: legal_name, role: name, term: gleif entity }
    - { table: gleif_parents, column: child_lei, role: identifier, key_space: lei, term: gleif parent }
    - { table: wikidata_companies, column: qid, role: identifier, key_space: wikidata_qid, term: wikidata company }
    - { table: wikidata_companies, column: lei, role: identifier, key_space: lei, term: wikidata company lei }
    - { table: wikidata_companies, column: name, role: name, term: wikidata company }
    canonical:
    - { table: gleif_entities, column: legal_name }
    - { table: wikidata_companies, column: name }
    normalization:
      identifier:
        wikidata_qid: [trim, uppercase]
- name: country
  definition: A country or territory with an ISO 3166-1 code.
  domains: [reference]
  approve: true
  entity:
    groundings:
    - { table: wikidata_countries, column: qid, role: identifier, key_space: wikidata_qid }
    - { table: wikidata_countries, column: name, role: name }
    normalization:
      identifier:
        wikidata_qid: [trim, uppercase]
- name: customer
  definition: A company that buys from us.
  domains: [crm]
  approve: true
  edges: [{ to: company, rel_type: KIND_OF }]
- name: customer lei
  definition: The Legal Entity Identifier sales recorded for a customer.
  domains: [crm]
  approve: true
- name: gleif entity
  definition: A legal entity as GLEIF registers it.
  domains: [reference]
  approve: true
  edges: [{ to: company, rel_type: KIND_OF }]
- name: gleif parent
  definition: A legal entity that GLEIF records as consolidated by a direct parent.
  domains: [reference]
  approve: true
- name: wikidata company
  definition: A listed company as Wikidata describes it.
  domains: [reference]
  approve: true
  edges: [{ to: company, rel_type: KIND_OF }]
- name: wikidata company lei
  definition: The Legal Entity Identifier Wikidata holds for a company.
  domains: [reference]
  approve: true
```

כל עמודת LEI היא מזהה במרחב המפתחות `lei`, ולכן מספרי LEI שווים מותאמים במדויק, לא משנה מה השמות אומרים. מזהה הפריט של Wikidata מקבל מרחב מפתחות משלו. Provisa כבר יודעת איך לנרמל LEI; סוג שאתם נותנים לו שם צריך כללים משלו.

הרשימה הקנונית מחליטה איך קוראים לחברה. השם המשפטי של GLEIF בא ראשון, ואחריו זה של Wikidata. לקוח שאף אחד מהם לא מכיר שומר על השם שה-CRM שלכם נתן לו.

הקשר ההיררכי של GLEIF, `CHILD_OF`, נותן לכל חברה קשת לחברת האם הישירה שלה. קשר המדינה של Wikidata, `BASED_IN`, נותן לכל חברה קשת למדינה שלה. שתי קשתות המונחים אומרות את אותו הדבר על המונחים; הרשומות מתחברות בלעדיהן.

`parent_lei` נשארת בלי עיגון בכוונה. אילו עוגנה לצד `child_lei`, היא הייתה אומרת שחברה בת וחברת האם שלה הן אותה חברה.

## לראות את התוצאה {: #see-the-result }

Provisa בונה קודם את הישויות ואחר כך את הקשתות ביניהן, לפי לוח הזמנים שלה. **Refresh** בדף Entities בונה ישות מיד. כשהבנייה הסתיימה, שאלו אילו לקוחות GLEIF ו-Wikidata זיהו:

```sql
SELECT c.customer_name, h.display_name, g.raw_value AS gleif_lei, w.raw_value AS wikidata_item
FROM "crm"."customers" AS c
JOIN "crm"."crm_entity_links" AS l
  ON l.raw_value = c.customer_name AND l.source_ref = 'customers.customer_name'
JOIN "entities"."company" AS h ON h.hub_key = l.hub_key
LEFT JOIN "reference"."reference_entity_links" AS g
  ON g.hub_key = h.hub_key AND g.source_ref = 'gleif_entities.lei'
LEFT JOIN "reference"."reference_entity_links" AS w
  ON w.hub_key = h.hub_key AND w.source_ref = 'wikidata_companies.qid'
ORDER BY c.customer_name
```

| customer_name | display_name | gleif_lei | wikidata_item |
| --- | --- | --- | --- |
| Fourth Coffee | Fourth Coffee | | |
| HSBC Bank USA, N.A. | HSBC BANK USA, NATIONAL ASSOCIATION | 1IE8VN30JCEQV1H4R804 | |
| Nike, Inc. | NIKE, INC. | 787RXPR0UX0O0XUXPZ81 | Q483915 |

Nike היא שורה אחת בשלושתם. HSBC Bank USA נמצא ב-GLEIF אבל אינו נסחר בעצמו, ולכן לטבלה של Wikidata אין התאמה. את Fourth Coffee מכיר רק ה-CRM שלכם.

בעלות היא הליכה במעלה `CHILD_OF`:

```cypher
MATCH (c:Entities:Company)-[:CHILD_OF*1..8]->(p:Entities:Company)
WHERE c.displayName = 'HSBC BANK USA, NATIONAL ASSOCIATION'
RETURN p.displayName AS parent
```

היא מחזירה כל חברה שמעל HSBC Bank USA, עד HSBC Holdings plc.

## אותה הגדרה בממשק {: #the-same-setup-in-the-ui }

הוסיפו את התיקייה של GLEIF כמקור קבצים בדף **Sources**, ואז בחרו **Wikidata**, שממלא את נקודת הקצה ואת הרענון היומי. רשמו את הטבלאות ב-**Tables**, והדביקו כל שאילתת Wikidata כטבלה מותאמת אישית. שני הקשרים נכנסים ל-**Relationships**, שם אתם גם מאשרים את הסוג שלהם.

מונחים נוצרים ב-**Ontology**. תנו ל-`company` ולמונחים שתחתיו את אותן קשתות כמו בתצורה, ואז בחרו **Make an entity** בחלונית של `company` ואשרו את התפקיד של כל עמודה. עשו את אותו הדבר ל-`country`. פתחו את `company` בדף **Entities** כדי לסדר את המקורות הקנוניים שלו ולקבוע את הכללים ל-`wikidata_qid`.

## לשמור על עדכניות {: #keep-it-current }

שני המקורות מוגשים מרפליקה שמתרעננת פעם ביום (`replicate: 0`, `cache_ttl: 86400`), וישות נבנית מחדש כשהקלטים שלה משתנים. Wikidata לא צריכה שום דבר נוסף. עבור GLEIF, הריצו שוב את שתי הצהרות ה-`COPY` על הורדה חדשה, מתוך עבודה מתוזמנת אם אתם רוצים את זה מדי יום.

מרשמים אחרים פועלים לפי אותו דפוס: עגנו את המזהה של המרשם במרחב מפתחות שהנתונים שלכם חולקים.
