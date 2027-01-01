<!-- markdownlint-disable MD046 -->
<!-- MD046 off: mkdocs-material `===` content-tab bodies are indented, which the linter
     misreads as indented code blocks; the fenced code blocks below are required for rendering. -->

# Data Modeling (Entities & Facts)

Provisa gives you two declarative primitives, `entity` and `fact`, which cover the building blocks every star schema and Data Vault is put together from. Declare the spec, and Provisa lowers it to exactly the materialized-view, bitemporal and relationship definitions you would otherwise write by hand.

## What entities and facts are

An **entity** is a keyed, deduplicated, optionally-historized projection of a source relation. You
name it, point it at a source, declare the entity key and the attributes you want to carry,
and choose a history mode. Provisa writes the view SQL and registers the MV. When history is
enabled, the MV is bitemporal: it declares the entity key as its `business_key` together with
the valid-time and recorded-time columns you name.

A **fact** is a join to entity keys, reduced to a declared grain, with aggregated measures. Provisa writes an aggregate-MV query (`GROUP BY` grain + FK columns) and registers a relationship for each declared dimension link. A fact with no measures is a pure key set, which is the Data Vault link pattern.

Both constructs are IR. The generated definitions move across engines without remodeling, whether materialized in Oracle or Databricks or left virtual over an MPP engine.

## History modes

Three modes are available on an entity:

| Mode | Meaning |
| --- | --- |
| `none` | Current-only. No history. |
| `scd2` | Track every change, keyed on the entity key. |
| `snapshot` | Track every refresh, keyed on the entity key. |

`scd2` and `snapshot` both keep every version, and Provisa picks how it stores them. Either one
needs a valid-time column and a recorded-time column (`validTime`, `recordedTime`): the date your
business gives the record, and when this version was entered or changed.
[Views with history](configuration.md#views-with-history-time-travel) explains the two times.

Facts have no history mode of their own; their coverage over time comes from the history of the entities underneath.

## Measures and aggregations

Measures are declared as `column:agg` pairs. Supported aggregations:

`sum` &nbsp;`avg` &nbsp;`min` &nbsp;`max` &nbsp;`count`

The default aggregation is `sum`.

## Worked example: Customer entity + Sales fact

### The source tables

- `raw.customers`: id, name, region, tier, effective_date, updated_at
- `raw.orders`: order_id, customer_id, amount, quantity

### Register the Customer entity

=== "Admin UI"

    1. Open **Tables** and click **+ Model**.
    2. Choose **Entity (dimension)**.
    3. Fill the form:
       - **Name:** `Customer`
       - **Source relation:** `raw.customers`
       - **Domain:** *(your domain)*
       - **Business key:** `id`
       - **Attributes:** `name, region, tier`
       - **Keep history:** `Bitemporal`
       - **Valid time:** `effective_date`
       - **Recorded time:** `updated_at`
    4. Click **Create**.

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

Provisa generates and registers this bitemporal MV:

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- registered as a bitemporal MV: business_key ["id"], valid_time effective_date,
-- recorded_time updated_at
```

### Register the Sales fact

=== "Admin UI"

    1. Click **+ Model** again.
    2. Choose **Fact**.
    3. Fill the form:
       - **Name:** `Sales`
       - **Source relation:** `raw.orders`
       - **Domain:** *(your domain)*
       - **Grain:** `order_id`
       - **Measures:** `amount:sum, quantity:sum`
       - **Dimensions:** `Customer:customer_id`
    4. Click **Create**.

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

Provisa generates and registers:

```sql
SELECT "order_id", "customer_id",
       SUM("amount") AS "amount",
       SUM("quantity") AS "quantity"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id"
```

Plus one registered relationship: `Sales.customer_id → Customer` (cardinality: many-to-one).

## The Model form (admin UI)

The **+ Model** button appears on the **Tables** page (tooltip: "Model an entity or fact (star
schema / Data Vault)"). Click it to open the entity/fact form. The arrow beside it opens a menu
with three choices:

| Menu item | Opens |
| --- | --- |
| **Entity/Fact** | The entity/fact form, the same as clicking **+ Model** |
| **Star Schema** | The [star schema wizard](#the-modeling-wizards) |
| **Data Vault** | The [Data Vault wizard](#the-modeling-wizards) |

Each opens in the detail panel beside the table list.

A segmented control at the top of the entity/fact form switches between **Entity (dimension)** and **Fact**.

### Entity fields

| Field | Required | Notes |
| --- | --- | --- |
| Name | yes | The MV name in the catalog |
| Source relation | yes | Dotted relation, e.g. `raw.customers` |
| Domain | yes | Domain the MV belongs to |
| Business key | yes | Comma-separated key column(s), e.g. `id` |
| Attributes | no | Comma-separated attribute columns, e.g. `name, region, tier` |
| Keep history (Time Travel) | no | `Off` or `Bitemporal`; default is `Off` |
| Valid time | with history | The column holding the date your business gives the record |
| Recorded time | with history | The column holding when this version was entered or changed |

### Fact fields

| Field | Required | Notes |
| --- | --- | --- |
| Name | yes | The MV name in the catalog |
| Source relation | yes | Dotted relation, e.g. `raw.orders` |
| Domain | yes | Domain the MV belongs to |
| Grain | yes | Comma-separated grain column(s), e.g. `order_id` |
| Measures | no | `col:agg` pairs, comma-separated, e.g. `amount:sum, quantity:sum` |
| Dimensions | no | `Entity:fk_column` pairs, comma-separated, e.g. `Customer:customer_id` |

When `agg` is omitted in a measure (`amount` instead of `amount:sum`), it defaults to `sum`.

## The modeling wizards

If you think in star schemas or Data Vault, you don't have to translate your design into entities
and facts yourself. The **Star Schema** and **Data Vault** items on the **+ Model** menu each open a
wizard that asks its questions in that method's words. It then creates the entities, facts and
relationships the answers call for. The wizards create tables through the same `registerEntity`
and `registerFact` lowering as the form, so what they make is ordinary entities and facts.

A step that is not complete says what it still needs. Pick the domain on the first step.
Every table the wizard creates is registered in it.

### Star schema wizard

| Step | What it asks |
| --- | --- |
| Business process | The process the fact records (it names the fact table), the registered table where its events are recorded, and the fact type: transaction, periodic snapshot or accumulating snapshot |
| Grain | What one row of the fact stands for, in words and as the column(s) that identify it |
| Dimensions | For each dimension: its name, the fact column that points at it, and either an existing dimension to share (a conformed dimension) or its own table, key and attributes. How it handles change: type 1 (overwrite), type 2 (keep every version) or snapshot. Type 2 and snapshot need a valid-time and a recorded-time column |
| Measures | The numeric columns, each with its aggregation and whether it is additive, semi-additive or non-additive |

Each new dimension becomes an entity keyed on its business key, with `scd2` or `snapshot`
history for type 2 or snapshot. The fact becomes a fact at the declared grain, with a dimension
link to each dimension.

### Data Vault wizard

| Step | What it asks |
| --- | --- |
| Hubs and business keys | For each core business concept: its name, the record source it is loaded from, its business key, and an optional same-as table pairing a master key with a duplicate |
| Links | For each unit of work: the link table, the two or more hubs it relates with each hub's key column, and whether the relationship can end |
| Satellites | For each satellite: the hub or link it describes, its table, the column(s) holding that hub's or link's key, its attributes, why they are grouped (source, rate of change or sensitivity), and an optional multi-active key. History depth (every version, or current values only) applies to all satellites |
| Business vault | Optional rules that derive values from the raw vault, such as `lifetime value = sum of order totals` |

What each answer becomes:

| Data Vault artifact | Created as |
| --- | --- |
| Hub | An entity keyed on the business key, with no history |
| Same-as link | A fact with no measures, relating the hub to itself |
| Link | A fact with no measures whose grain is the participating keys, related to each hub |
| Effectivity satellite (a link that can end) | An entity keyed on the link's keys, with valid and recorded time, related to its link |
| Satellite | An entity keyed on its hub's business key (plus its multi-active key, if any), related to its hub |
| Link satellite | An entity keyed on the link's keys, related to its link |
| Business vault rule | Not created. It is written into the description of the table it derives from, for you to build as a view |

Each satellite and effectivity satellite is related to its hub or link many-to-one, so a query can
walk from a hub to its descriptive history. With **Every version** chosen, satellites keep `scd2`
history and need valid-time and recorded-time columns.

### Review and create

Before anything is created, the last step shows what each answer becomes in Provisa. Each table is
listed as an entity or a fact with its key or grain, history, measures, relationships and a draft
description. Its name is prefilled with the method's convention, and you can edit it there.

| Method | Prefixes |
| --- | --- |
| Star schema | `dim_`, `fact_` |
| Data Vault | `hub_`, `lnk_`, `sat_` |

For example, a hub for the concept "Customer" is proposed as `hub_customer`, and an effectivity
satellite of a link "places order" as `sat_places_order_effectivity`. Clear the prefix if the
people who query the tables should not see it.

**Create** registers the entities first, then the facts, then the relationships. The first refusal
stops it. Tables already created stay created, and the result lists each table as created, refused
(with the reason) or not created.

The wizard only creates. It never edits or regenerates what it made. Change those tables in
**Registered Tables** or the entity/fact form, and revise their draft descriptions there.

## The GraphQL API

Both mutations live in the admin schema.

### `registerEntity`

```graphql
mutation RegisterEntity($input: EntityInput!) {
  registerEntity(input: $input) {
    success
    message
  }
}
```

`EntityInput` fields:

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `name` | String | — | Catalog name for the entity MV |
| `source` | String | — | Source relation (`schema.table` or quoted) |
| `domainId` | String | — | Domain id |
| `key` | [String] | — | Entity key column(s) |
| `attributes` | [String] | `[]` | Attribute columns to project |
| `history` | String | `"none"` | `"none"` \| `"scd2"` \| `"snapshot"` |
| `validTime` | String | `null` | Valid-time column; required when `history` isn't `"none"` |
| `recordedTime` | String | `null` | Recorded-time column; required when `history` isn't `"none"` |
| `visibleTo` | [String] | `["public"]` | Role visibility list |
| `description` | String | `null` | The registered table's description |

### `registerFact`

```graphql
mutation RegisterFact($input: FactInput!) {
  registerFact(input: $input) {
    success
    message
  }
}
```

`FactInput` fields:

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `name` | String | — | Catalog name for the fact MV |
| `source` | String | — | Source relation |
| `domainId` | String | — | Domain id |
| `grain` | [String] | — | Grain column(s) for the GROUP BY |
| `measures` | [MeasureInput] | `[]` | `{ column, agg }` pairs |
| `dimensions` | [DimRefInput] | `[]` | `{ entity, via }` pairs |
| `visibleTo` | [String] | `["public"]` | Role visibility list |
| `description` | String | `null` | The registered table's description |

`MeasureInput`: `{ column: String, agg: String }`; `agg` defaults to `"sum"`.

`DimRefInput`: `{ entity: String, via: String }`, where `entity` is the referenced entity name and `via` is the FK column on the fact source.

On success, `registerFact` returns a message of the form:
`Fact 'Sales' registered with 1 dimension link(s)`.

## Kimball star schema and Data Vault

Neither pattern requires separate tooling. The same two primitives compose into both.

The [modeling wizards](#the-modeling-wizards) build either one from questions asked in the method's own terms. The walkthroughs below show the primitives underneath, written by hand.

### Kimball star schema

This walkthrough builds a three-dimension star. Two source tables are new:

- `raw.products`: `product_id`, `name`, `category`, `list_price`
- `raw.date_spine`: `date_key`, `year`, `quarter`, `month`

`raw.orders` also gains `product_id` and `order_date` columns here.

#### Choosing SCD type

History mode is the only dial between SCD Type 1 and Type 2:

| SCD type | History mode | Effect |
| --- | --- | --- |
| Type 1 (current only) | `none` | MV rebuilt on refresh; no row history |
| Type 2 (versioned) | `scd2` | Bitemporal MV; each change adds a new version keyed on the entity key |

Use `scd2` when downstream queries need to join a dimension as it was at transaction time, such as a customer's tier at the moment of purchase instead of their current tier. Use `none` for stable lookups. A date spine never changes, and a product catalog where you only need the current price can rebuild on every refresh.

#### Grain decision

The grain is the lowest level of detail the fact answers. `order_id` gives one row per order and keeps the ability to count distinct orders and join to any dimension at the order level. A coarser grain, say `["customer_id", "order_date"]`, pre-aggregates across orders and throws that detail away for good. Declare the narrowest grain the business needs; coarser rollups are cheap to derive later.

#### Register the dimensions

**Customer** (SCD Type 2, because tier changes must be preserved):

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

Generates a bitemporal MV keyed on `id`:

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- bitemporal MV: business_key ["id"], valid_time effective_date, recorded_time updated_at
```

**Product** (SCD Type 1, because only the current catalog is needed):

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

Generates an ordinary MV rebuilt on refresh:

```sql
SELECT "product_id", "name", "category", "list_price" FROM "raw"."products"
```

**DateDim** (no history, because a date is immutable):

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

Generates:

```sql
SELECT "date_key", "year", "quarter", "month" FROM "raw"."date_spine"
```

#### Register the Sales fact across three dimensions

The grain is `order_id`, with three dimension references of one FK column each. Both measures are additive sums.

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

Provisa computes `group_cols = dedup([grain] + [dim FKs])`
= `["order_id", "customer_id", "product_id", "order_date"]` and generates:

```sql
SELECT "order_id", "customer_id", "product_id", "order_date",
       SUM("amount")   AS "amount",
       SUM("quantity") AS "quantity"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id", "product_id", "order_date"
```

Three relationships are registered automatically:

| Relationship | Cardinality |
| --- | --- |
| `Sales.customer_id → Customer` | many-to-one |
| `Sales.product_id → Product` | many-to-one |
| `Sales.order_date → DateDim` | many-to-one |

#### Conformed dimensions

A conformed dimension is registered once and referenced by name from any number of facts. Suppose
`raw.returns` holds `return_id`, `customer_id`, `product_id`, and `amount`. The Returns fact reuses
Customer and Product without re-registering them:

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

Both `Sales` and `Returns` point to the same `Customer` and `Product` entities. Provisa's join
paths enforce that queries through either fact traverse the same dimension definition.

---

### Data Vault

The same primitives map directly onto Data Vault vocabulary:

| DV artifact | Primitive | History |
| --- | --- | --- |
| Hub | `entity` | `none` (entity keys only) |
| Satellite | `entity` | `scd2` or `snapshot` (attribute history beside the hub key) |
| Link | `fact` with no measures | — |
| Bridge / aggregate link | `fact` with measures | — |

The example builds a minimal vault over `raw.customers` and `raw.orders`.

#### Hubs

A hub holds the entity key and nothing else. `attributes: []` with `history: "none"` produces a
deduplicated current key set; attribute history lives entirely in the satellite.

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

Generates:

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

Generates:

```sql
SELECT "order_id" FROM "raw"."orders"
```

#### Satellite

The satellite sits beside the hub key and carries full attribute history. Use `scd2` to track
every change, or `snapshot` to track every refresh.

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

Generates:

```sql
SELECT "id", "name", "region", "tier", "effective_date", "updated_at" FROM "raw"."customers"
-- bitemporal MV: business_key ["id"], valid_time effective_date, recorded_time updated_at
```

`CustomerSat` and `CustomerHub` both key on `id`. The hub is the stable join target; the satellite
provides point-in-time attribute access through the bitemporal layer.

#### Link (measureless fact)

A link records which hub keys occurred together. It holds keys only and no measures, and Provisa leaves out the `GROUP BY` when `measures` is empty.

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
No measures, so no `GROUP BY`. Generates:

```sql
SELECT "order_id", "customer_id" FROM "raw"."orders"
```

Two relationships registered: `OrderCustomerLink.customer_id → CustomerHub` and
`OrderCustomerLink.order_id → OrderHub`, both many-to-one.

#### Bridge / aggregate link

Add measures to the link and Provisa emits the `GROUP BY`, producing a pre-aggregated bridge. At
`order_id` grain with one customer per order, the result is one aggregated row per order:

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
(the duplicate `order_id` from the dimension list is dropped by `_dedup`). Generates:

```sql
SELECT "order_id", "customer_id", SUM("amount") AS "amount"
FROM   "raw"."orders"
GROUP BY "order_id", "customer_id"
```

The model does not decide the methodology. Grain, conformance, SCD choice, and the hub/satellite
split remain the modeler's decisions. Provisa executes them.

## Computed columns

A **computed column** is a value worked out from the other columns of the same row, such as a full name or a net amount. You write it once on the table, and every query that reads it gets the same definition.

Open the table on the Tables page, edit it, and choose **Computed column** in its Columns section. Give the column a name and an expression, then save the table. In a configuration file, list it under the table:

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

The expression is PostgreSQL SQL, whichever database holds the table. It can use another computed column, as `is_large` does here. Aggregates, window functions, subqueries and columns of other tables are refused when you save, and so are two columns that depend on each other. An aggregate over many rows belongs in a [metric](#metrics).

You read a computed column in SQL by its name, like any stored one: in the select list, a filter, a join, a grouping or an ordering. It is read-only.

```sql
SELECT is_large, sum(net_amount)
FROM sales.orders
GROUP BY is_large;
```

The value is computed from what your role can read. If a column it uses is masked for you, the expression sees the masked value. If that column is hidden from you, the computed one is hidden too. A rule can also mask or hide the computed column itself.

Provisa sends the expression to the source when the source can evaluate it exactly. Otherwise the engine computes it from the columns it reads. `EXPLAIN` says which of the two happened for each computed column. In [lineage](lineage.md), the computed column appears as its own step between the stored columns and whatever reads it, with its expression on the line.

## Metrics

A **metric** is a named, governed aggregate definition with no grain of its own. The grain, meaning the dimensions the aggregate is broken out by, is bound by the caller at query time instead of at definition time. That's what sets a metric apart from a view. A view fixes the grain when it's created, and a metric stays open until it's queried.

### The Metric object

| Field | Required | Notes |
| --- | --- | --- |
| `name` | yes | snake_case, e.g. `net_revenue`. Validated: `[a-z][a-z0-9_]*` |
| `expression` | yes | Aggregate ANSI-SQL; must include at least one aggregate function |
| `datatype` | no | Result type hint, e.g. `number`, `integer` |
| `description` | no | Human-readable business definition |
| `ai_context` | no | Text for AI consumers; projects to MCP tools, pg_description, GraphQL docs, and Ossie export |
| `visible_to` | no | Role list; defaults to `["*"]` (all roles) |
| `public` | no | `true` lists the metric in every domain instead of only the domains its tables belong to. It grants nothing: `visible_to` still decides who reads it. Defaults to `false` |
| `from_fact` | — | Set automatically when the metric was generated from a fact measure |

Column references inside the expression must be qualified with their table (`orders.amount`). An unqualified column is a hard error when the metric is expanded, and nothing lets it pass with a warning.

The metric repository validates the expression on every write. An expression that does not parse or
contains no aggregate function is rejected; it is never stored.

Example config entry:

```yaml
metrics:
  - name: net_revenue
    expression: "SUM(orders.amount) - SUM(orders.refunds)"
    datatype: number
    description: "Order revenue after refunds"
    ai_context: "Net revenue: total order amounts minus approved refunds. Use for P&L."
```

### Querying a metric

The compiler reserves the `metrics` schema, and every metric can be addressed as a virtual relation inside it. Query it like a table, and the columns you select become the dimension set and the GROUP BY:

```sql
-- Scalar total (no dimension)
SELECT value FROM metrics.net_revenue;

-- Broken out by region and month
SELECT region, month, value FROM metrics.net_revenue GROUP BY region, month;
```

The compiler rewrites this into a real grouped aggregate over the underlying semantic tables before
governance runs, so RLS and masking apply to the actual columns.

`SELECT *` against a metric relation is refused. Name the dimension columns and `value` explicitly.

When a metric's expression spans multiple tables, the compiler joins them through registered
relationships. A dimension that is a column of a directly-referenced table resolves to that table.
A dimension one relationship hop away is joined in automatically. Two hops or an ambiguous
dimension is a hard error naming the offender.

### Metrics from fact specs

When you register a fact, each declared measure auto-registers a corresponding Metric object.
The metric's `from_fact` field records the source fact table name, and the valid grouping
dimensions are the entity attributes reachable over the fact's FK relationships.

Auto-registered metrics appear on the Metrics page with a **fact** badge. You can edit them like
any other metric.

### Metric-composed views (view_metrics)

A `view_metrics` view closes a metric's grain at definition time. Declare the metric names,
dimension columns, and optional filters; the compiler generates the SELECT.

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

The compiler generates (for this example):

```sql
SELECT orders.region AS region, orders.month AS month,
       SUM(orders.amount) - SUM(orders.refunds) AS net_revenue
FROM orders
WHERE orders.status = 'completed'
GROUP BY orders.region, orders.month
```

`view_metrics` and `view_sql` are mutually exclusive on the same table.

**Auto-regeneration on metric change.** When a metric's expression is updated, every
`view_metrics` view that references it recompiles and the new SQL is persisted immediately.
The view cannot drift from the metric definition by construction.

**Inline `metric()` calls in free-hand view SQL.** Hand-written `view_sql` can also reference
metrics via `metric('name')`. The compiler replaces each call with the metric's expression and
records a lineage edge. This gives free-hand views the same recompile-on-change property when
they reference a metric rather than copy its formula.

Note: views from the config file that use inline `metric()` calls regenerate when the config reloads, and a metric upsert doesn't regenerate them.

### The Metrics admin page

Open the **Metrics** nav item to manage governed metrics. Click a row to expand a read-only detail
panel; click **Edit** inside it to switch to inline editing (no modal). **New Metric** opens an
inline creation card above the table. The delete confirmation is the only modal on the page.

The create/edit form offers a three-picker builder for fact-sourced metrics: choose the source
fact table (filtered to `modelingRole=fact`), a measure column, and an aggregate function
(`SUM`, `AVG`, `COUNT`, `MIN`, `MAX`). The datatype is derived automatically:
`COUNT → bigint`, `AVG → numeric`, `SUM/MIN/MAX → the measure column's type`.
For anything else, type the expression yourself.

## Moving between engines

Every registration call goes through the same path as a hand-written MV. The entity and fact spec is an intermediate representation; it isn't a template or a macro. The warehouse it targets is a property of the deployment, and the model doesn't name it. Change the target engine, and the same `entity` / `fact` declarations materialize there, because the generated SQL and the bitemporal history are engine-neutral by design.
