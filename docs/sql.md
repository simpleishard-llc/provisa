# SQL

Provisa reads PostgreSQL's SQL, over the names of your model. This page covers the tools for writing it in the browser and the two clauses Provisa adds to PostgreSQL. The same statement gives the same answer whichever engine runs it, and the same rights apply however it is written.

## Writing SQL in the browser

The SQL page has an editor and a **Canvas**. The Canvas draws the same statement as tables and joins, so a change in one shows in the other. Drag tables onto it from the sidebar to start a query.

### Find how tables connect

You don't need to know the joins in advance. Shift-click two or more tables on the Canvas and choose **How do these connect?** Provisa lists the shortest ways to get from one to the other through approved relationships, and describes each in a sentence:

> Each orders row matches one customers row.

Point at a route to preview it. **Add these tables** puts it in the query, along with any tables it passes through. A table that joins to nothing else is marked **Not connected**, and you can ask the same question about it alone.

Joins the Canvas adds keep rows that have no match. Turn on **Keep only matches** to drop them, or set the type of a single join by clicking it.

### Ask Polly where you are working

Select part of a statement and press Ctrl+' (⌘' on a Mac). A small box opens under the selection, where Polly can explain the SQL, fix it, optimize it or do what you type. The same box opens from an error message and from a result column's header.

Your statement stays as it is until you choose **Replace selection** or **Insert below**. If you edited the text in the meantime, nothing is written and the box says why. **Continue in Polly** moves the exchange to her panel.

As you type, the SQL editors suggest your domains, their tables and columns, and the keywords, functions and types you can use here. Statements Provisa does not run, such as `COPY`, `GRANT` and `VACUUM`, are not suggested. A command that sends native SQL to a source is the exception: its editor suggests PostgreSQL's own words.

## PIVOT and UNPIVOT

PostgreSQL has neither clause. Provisa adds both, in the form SQL Server's T-SQL uses, with double quotes around names where T-SQL has brackets. They work in the SQL explorer, over pgwire and Flight SQL, and in the definition of a view.

Each stands on an item of `FROM`: a table, a view or a subquery.

### PIVOT: rows into columns

```sql
FROM source PIVOT (aggregate(value) FOR column IN ("email", "phone")) AS name
```

Take a table with one row for each value a customer has:

| hub_key | key_space | value |
| --- | --- | --- |
| 1 | email | `a@example.com` |
| 1 | phone | 555-0100 |
| 2 | email | `b@example.com` |

This gives one row for each `hub_key`, with a column for each listed name:

```sql
SELECT *
FROM (SELECT hub_key, key_space, value FROM entities.customer__values) AS v
PIVOT (MAX(value) FOR key_space IN ("email", "phone")) AS g
```

| hub_key | email | phone |
| --- | --- | --- |
| 1 | `a@example.com` | 555-0100 |
| 2 | `b@example.com` | null |

- **What it groups by.** Every column of the source that the clause does not name. Select only the ones you want in a subquery, as above.
- **The listed names.** Each is the value looked for and the name of the column made. It is converted to the type of the column it is compared with, so `FOR year IN ("2024", "2025")` works on an integer. To give a column another name, do it in the `SELECT` list.
- **The values must be listed.** `FOR key_space IN (ANY)` and a subquery are refused, because the columns of an answer are known before it runs.
- **One aggregate**, and the name after `AS` is required.

### UNPIVOT: columns into rows

```sql
FROM source UNPIVOT (value FOR column IN ("email", "phone")) AS name
```

This gives one row for each listed column of each row. `value` and `column` are the names of the two columns made:

```sql
SELECT id, kind, value
FROM crm.people
UNPIVOT (value FOR kind IN ("email", "phone")) AS u
```

A column that is null gives no row. The listed columns must have a common type. Where they do not, cast them to one in a subquery.

### What each stands for

Both are shorter ways to write SQL you could write by hand. Provisa replaces them with it before anything else reads the statement, and no engine is sent either clause. The first example means:

```sql
SELECT hub_key,
       MAX(CASE WHEN key_space = 'email' THEN value END) AS email,
       MAX(CASE WHEN key_space = 'phone' THEN value END) AS phone
FROM entities.customer__values
GROUP BY hub_key
```

So rights apply as they do to that statement. Row rules and masks apply to the source first, and where `value` is masked for your role, `email` and `phone` hold masked values. A PIVOT groups only by columns your role can see, and naming one it cannot see is refused.

A view saved with either clause is stored as the SQL it stands for, and its definition reads that way when you open it again. A PIVOT straight over a table groups by the columns the table has when the view is saved. To group by one added later, save the view again.

A clause Provisa cannot replace is refused with the reason, and is never left out of the statement. Three common reasons:

| Message says | Do this |
| --- | --- |
| The columns of the source are not known here | Name them in a subquery: `FROM (SELECT a, b FROM ...) AS source PIVOT (...)` |
| Its result would have two columns of one name | Leave the other column out of the subquery, or give it another name there |
| It stands on a join | Put the join in a subquery that names its columns |

## Stars PostgreSQL doesn't have

Some engines accept a star that stands for columns picked by a pattern, or a star in places PostgreSQL has none. Provisa refuses these on every engine, in a query and when you save a view:

- `COLUMNS(...)`
- a star with a pattern, as in `* LIKE 'a%'`, or with `ILIKE`, `SIMILAR TO` or `GLOB`
- `ORDER BY *`, `(*)`, `ROW(*)` and `* AS name`

The message names the form and asks you to name the columns. PostgreSQL's own stars work as usual, `t.*`, `count(*)` and `ROW(t.*)` among them.
