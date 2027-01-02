# Security Model

Every query passes the same governance, whichever language it's written in (GraphQL, SQL, Cypher) and however it arrives (REST, gRPC, Arrow Flight, JDBC, WebSocket). There is no path around it.

The checks run in order. A request has to pass each one before the next is looked at.

[Access Model](access-model.md) covers how scope, capabilities, read constraints and write restrictions combine into a role's rights.

## Seven dimensions

Seven dimensions govern access to data and processing features.

| Dimension | Question it answers | Where it is set |
|-----------|---------------------|-----------------|
| Capabilities | Which features may a role use? | [Rights Model](#rights-model) |
| Domains | Which tables and catalog entries does a role reach? | [Layer 2: Domain access](#layer-2-domain-access) |
| Column restrictions and write restrictions | Which columns may a role read or write? | [Column Permission Model](#column-permission-model) |
| Column scopes | How far does a column reach beyond named roles? | [Column Permission Model](#column-permission-model) |
| Masks | What value does a column a role reads show to it? | [Column-Level Masking](#column-level-masking) |
| Row rules | Which rows of a reachable table does a role see? | [Row-Level Security (RLS)](#row-level-security-rls) |
| Regions | Where may data be stored and processed? | [Data residency](#data-residency) |

Who holds these rights is settled by how roles are held: assigned directly, derived from user attributes, or assembled at request time as a meta-role. See [Roles: granted, derived and meta](#roles-granted-derived-and-meta).

Fakes protect an environment and are no dimension of access: a test environment serves sensitive columns faked to every role.

### Identity is the boundary

Provisa never authorizes a person. Your identity provider proves who someone is. After that, a request carries only its roles and attribute values, plus the region it came through. Every column restriction, write restriction, mask, row rule and residency decision is written against those alone, so a rule keeps working when people change jobs.

This is also why no read constraint names an individual. A rule per person has to be revisited every time that person's job changes, and the number of rules grows with headcount instead of with the number of jobs. Rights written against roles and attributes grow with the organization's structure. What you grant a person is a role, or an entitlement that selects within the role's ceiling. See [Read constraints and grants](access-model.md#read-constraints-and-grants).

Roles come from the identity provider's claims. When the provider does not carry them, they come from Provisa's own assignment store (`assignments_source`, see [Authentication](#authentication)). Attribute values come from the provider, and an organization's own record of a member can override one.

For small teams and development, Provisa includes a minimal identity provider. The `basic` provider keeps local accounts, which you manage under Admin › Security › Local users. It stands in for an identity provider and changes nothing about authorization, so a team can start with local accounts and later move to its organization's provider without changing a rule.

### Hierarchies and inheritance

Capabilities and domains both form hierarchies, with their own rules.

A role holds the union of its own capabilities, column restrictions, write restrictions and residency and every ancestor's. Row rules compound differently. A role's own rule stands, and when it has none its ancestors' rules are ORed together. Adding a parent never lifts a row rule. Rate limits and similar properties come from the role itself or the first ancestor that sets one, searched depth-first. Domain reach does not pass down roles; each role names its own reach. Nothing in the model subtracts. See [Role Inheritance](#role-inheritance).

Granting a role a parent domain extends its reach to every domain under it, at any depth, including domains added later. Reach flows down and never up. A parent domain's row filter is ANDed into every child domain's tables. `own-domain` columns are an exception: only roles granted the child domain directly are served them, even when the column restriction names a role that reaches that domain through a parent. See [Domain hierarchy](access-model.md#domain-hierarchy).


## Layered Model

### Layer 0: Introspection filtering

A role is shown only the tables its `domain_access` reaches and the columns its `visible_to` rules allow. Anything else doesn't exist as far as that role can tell. It can't be queried, autocompleted or guessed at. The GraphQL schema, the SQL catalog and the query editor's schema browser all show the same narrowed view.

See [Schema Visibility](#schema-visibility).

### Layer 1: Public access

A column published with scope `public` is served to every role in the org, even one whose `domain_access` doesn't reach the table's domain. That role sees the table with its public columns and nothing else. A column with scope `listed` shows its table's name and its own name in every role's catalog, and serves nothing. Nothing is listed or public until whoever registered the table says so. See [Public columns](#public-columns).

### Layer 2: Domain access

Each role has a `domain_access` list of domain IDs, and a query that touches a table in any other domain is refused before it runs. This is the coarse ownership line. An HR role can't reach finance tables, however the SQL is written.

See [Rights Model](#rights-model).

### Layer 3: Row-level security

Once domain access is settled, the role's row filter for each table is added to every `SELECT` as a `WHERE` predicate, evaluated against the raw data. A regional manager who runs `SELECT *` on the shared orders table still gets back only their region's rows.

See [Row-Level Security (RLS)](#row-level-security-rls).

### Layer 4: Column visibility and masking

A column whose `visible_to` list leaves out your role is dropped from the output. A masked column has its values replaced before they leave the server, by a regex, a constant or a truncation. That holds in every query language and every output format.

See [Column Permission Model](#column-permission-model) and [Column-Level Masking](#column-level-masking).

### Layer 5: Predicate guard

You can't filter on a masked column. `WHERE` and `HAVING` refuse it when the query is parsed. Otherwise a caller could recover the real value by binary search, one filter at a time, even though every result it saw was masked.

### Relationship governance (V002)

A SQL join has to follow a relationship that has been registered and approved, and any other join is refused. Each relationship carries a reason and a description that tell people and AI why the path exists. Treat this as governance policy rather than a security boundary. Layers 2 to 5 hold whatever the joins look like, so getting around the guard exposes nothing the role couldn't read with two separate queries. Attempts to get around it are logged.

There are two ways past V002. The first is a capability: a role holding `ignore_relationships` can join relations the catalog doesn't cover. Of the seeded roles only `modeler` has it, because its job is to work the model out, and `analyst` doesn't.

The second needs two things at once:

1. **Role flag**: `relationship_guard: false` on the role definition (the default is `true`).
2. **Per-query opt-out**: the comment `--relationship-guard=false` in the SQL, or `// relationship-guard=false` in the Cypher.

Either one on its own does nothing.

**High-security mode pins the guard.** Under `security.mode: high` neither way works. `ignore_relationships` and `relationship_guard: false` are both ignored, and every join must be in the approved catalog. The redundancy is on purpose, so a production role given the capability by mistake still can't step outside the model.

**GraphQL** skips V002. Its relationships come from the model, so they're approved already.

**SQL and Cypher** apply V002 by default, with the two-condition opt-out above.

**pgwire** applies the same check as SQL. The `--relationship-guard=false` comment is stripped before the query reaches the database.

---

The layers stack. A role with domain access, row filters and masked columns has all of them in force at once. Adding a source, a column or a relationship doesn't mean touching every rule, because each layer is configured on its own and applies to any query that reaches what it governs.

---

## Rights Model

A role holds capabilities, and a capability opens a feature: querying, registering sources, editing the glossary, managing data quality checks. What the feature then reads or changes is limited by the role's read constraints and write restrictions. No capability reaches past them, and no role is a superuser. Bypassing relationship governance is a capability too, held by the standard Modeler role, and high-security mode ignores it.

Provisa ships standard roles, from Viewer up to Org admin, and you build your own roles as children of them. Each standard role does one job. Developer authors the model and writes no data; Data writer writes data; Member admin manages members and their roles. [Access Model](access-model.md#capabilities) lists each standard role and what it adds.

You may hold several roles, and by default you act with their union. What you may do in an environment comes only from the roles assigned to you there, so production is restricted by assigning narrower roles in it. [Environments](environments.md#authorization) shows how.

### Role Inheritance

Rights and role lists inherit differently.

| | Child role gets |
|---|---|
| **Rights** (capabilities, domains, regions) | What the child is given, narrowed to what its parent roles hold |
| **Role lists** (column restrictions, and the roles a metric, function or webhook names) | Every list that names a parent role admits the child too, beside the lists that name the child |

A role names its parents on the Security page under "Inherits from". A parent role that holds `query` and `export` can give a child role only `query`. That child holds `query`. Saving `export` on the child role is refused, naming that right, because no parent holds `export`. A role with no parents holds exactly what you give it.

You can give a child role reach to a domain only if you hold that domain yourself.

Row filters apply the same logic. A child role's row predicate is the child's own rule AND the OR of each parent's rules. A parent role with no row rule allows every row, so one permissive parent removes that restriction for the child role.

Properties (rate limit, row limit, session variables) come from the role itself first. When a role sets none, the first ancestor that declares one supplies it. Parents are searched depth-first, in the order the parents are declared.

Nothing in the model subtracts. A role that should lack an inherited capability needs narrower parents. [Access Model](access-model.md#no-deny) covers each other use of a deny.

## Roles: granted, derived and meta

Three kinds of role work together in Provisa's access model. The Roles page lists the first two together; a meta-role is never listed.

### Granted roles

A granted role is assigned directly to a user. It holds capabilities, domain access and row filters. When a child role has parent roles, the child holds what it is given, narrowed to what the parent roles hold. A parent role that holds a right does not automatically pass that right to a child role. The child must be explicitly given the right, and the child may only be given rights that at least one parent holds. Role lists work differently. A column restriction, metric, function or webhook that names a parent role admits every child role too. No explicit action is needed. A role with no capabilities can do nothing with data. It may carry a name or session values, be named by a command, or serve as a parent that only role lists name.

For how mask entries resolve through the role chain, see [Column-Level Masking](#column-level-masking).

### Expiring and unused grants

A grant Provisa holds can end. A grant given with an expiry is no longer held from that instant, on every request. A role can state `inactivity_days`: a grant of it that no request has depended on for longer than that, counted from the later of its last use and its creation, is removed. Roles that come from an identity provider's claims or role mappings are the provider's to time-limit, so set their expiry there. Derived roles and meta-roles never expire.

A request depended on a role when that role alone served it, or, when the request acts as several roles, when a column restriction of a table the statement read names the role. Acting as All does not count every held role as used. A grant's last use is recorded at most once a day.

Every 15 minutes each organization's sweep deletes the expired and unused grants and records each in the administrative trail as `role.expired` or `role.removed_inactive`. Wherever outgoing mail is configured, a single-organization deployment included, the holder and the organization's administrators are emailed `auth.role_grant_notice_days` days (default 7) before a grant ends, and the administrators are emailed when one is removed; where no mail is configured, the trail entry is the record. These notices are sent whatever a user's email preference says.

### Grants by email address

A role grant can name a person by their email address instead of by their user id. Each sign-in records whether the identity provider verified the person's email address. A grant by email attaches only to an account whose address was verified by the identity provider at sign-in. An address typed by an account holder on a local account, or one the provider never verified, matches no one. The grant waits as a pending grant until a person signs in with that verified address, at which point it attaches.

The grant goes to the person the identity provider vouches for. A person who controls a username does not automatically control the grants addressed to that name's email.


### Derived roles

A derived role comes from a user's attributes. The org declares which attributes become roles (`derived_roles`), each with a description. For each declared attribute `a` whose value `v` the user's attributes supply, the user holds the parent role `a` and its value role `a__v`: `region = eu` gives `region` and `region__eu`. No value means neither role.

The org's own record of a member wins over what the identity provider supplies. When both name the same attribute, the org's value is used and the provider's is marked overridden.

Derived roles carry no rights and are never assigned by hand. A column restriction, a mask or a row rule names them exactly as it names a granted role; a request names them in `X-Provisa-Role` and acts as them.

On the Roles page each declared attribute is a parent role marked *derived*, with its value roles listed under it as their values are seen. **Add role → Derived from attribute** declares one. Its panel shows the attribute, its description, the values seen so far and every mask, row rule and column restriction that names it or one of its value roles. It has no controls for granting it. A value role's description is generated: "Held when the user's region is eu".

Declare them in configuration as a list:

```yaml
derived_roles:
- attribute: region
  description: The subsidiary a member works for; region__eu marks EU staff.
```

Think of a JWT: its claims are facts about the person. Derived roles turn chosen facts into roles, so a column restriction can address them without creating a role per combination.

### Meta-roles

When a request names more than one role, Provisa builds an ephemeral meta-role identified as `meta:<ids sorted, joined by +>`. It is a single child of every role in the named set. The whole pipeline then runs with it as an ordinary single role.

Rights are the union of every member's. Row filters are the OR of each member's resolved filter; if any member that reads a table has no filter, the meta-role has none either. No filter means all rows. A meta-role is never stored, listed, or exported. It is rebuilt from its members when the model changes.

Each row's columns are masked and shown according to the roles whose row filter admitted that row. Of those roles, the least restrictive reading of the column applies, and a role that did not admit the row contributes nothing to how it is read. Masks apply where the table is read, before any join or aggregate, so an aggregate reads the masked values. Writes are checked the same way: a column is written on a row only where a role holding a write restriction on that column admits the row.

The audit record names every acting role, not the meta-role id. Since a meta-role is never stored, it has no description of its own. Wherever one is shown, its description is its members', each id with its own.

### Descriptions

Every role and every row rule says what it is for. An access review reads who may see what and why. A role or a rule nobody can explain is one nobody can review, so the description is required. A role, a derived parent role or a row rule with an empty one is refused by the configuration load, the admin API and the UI, with the reason. The Roles and Row rules lists show each description, and their detail panels show and edit it.

A role has one description, not one per domain. A general role that does not describe its responsibilities within a particular domain means that domain needs a role of its own, usually a child of the general role, which inherits its rights and describes what it does there.

### How a request names roles

A client sends one role, or a comma-separated set, in `X-Provisa-Role`. Each named role must be held. A role the identity is not assigned is refused.

Rights and data follow only the roles the request acts as. Holding a role is not acting as it. One role is that role; two or more act as their meta-role. An acting role that brought every held role's rights with it would mean nothing, so a request gets least privilege and the audit record names exactly what acted.

Named derived roles enter as qualifiers. A qualifier has no rights, domain access, masks or row filters of its own, so it is no member of the meta-role's rights. As a member with no masks it would unmask every column, and as one reading no table it would end every OR of row filters. It enters only the role lists. A column restriction or mask entry naming `region__eu` reaches a request that names that qualifier alongside a granted role.

An MCP client never acts beyond the roles it was given. A remote client names only roles its token's principal holds. A local stdio client names only roles within the set pinned in `mcp.role` (`PROVISA_MCP_ROLE`), and acts as that set when it names none; any other role is refused. A local client acts for the principal named in `mcp.principal` (`PROVISA_MCP_PRINCIPAL`), the user id a sign-in token carries for that person, so that person's entitlements narrow the pinned role exactly as they narrow the same person's queries on any other client. A local MCP server whose configuration names no principal refuses every call, naming the setting; one that names a principal who is not in the org refuses every call too.

An MCP client asks which role it acts as with the MCP tool `describe_role`. The answer is that role and what it is for (a meta-role with each of its members), and the roles the client may switch to, each with its description. It never carries a row rule, mask, column restriction or condition. Provisa never tells a client why a result was narrowed, and a result carries no "filtered" flag, because a role's data is its whole view, and a reason for what is missing would invite probing for it.

### What `+` means

`+` appears in two places with different meanings in each.

**In a restriction entry.** `analyst+region__eu` in a `visible_to` or `to` list means the reader holds all of them: `analyst` AND `region__eu` at once. An entry that is not a composite is a single role. Across a list's entries the rule is any one: a reader passes the restriction if it holds any entry.

**In a meta-role id.** `meta:analyst+engineer` is the server's identifier for the meta-role of the set {analyst, engineer}. Its rights are the union of both. A client never names the meta-role id directly; it names the roles it holds, and the server builds the meta-role.

### ABAC column rules as plain RBAC

An attribute-based policy asks: "can this user, with these attributes, see this column?" RBAC asks: "which roles can see this column?" Composite entries and derived roles make them the same question.

"Unmask this email only for an analyst in the EU" is a mask entry `{to: [analyst+region__eu], mask: null}`. Any reader holding both the `analyst` role and the `region__eu` derived role reads the column unmasked, with no policy language and no role per combination.

The trade-off is computation over enumeration. A small role catalogue keeps maintenance low, but "who can see this EU email?" becomes a computed answer. Composite entries are evaluated against each user's assignments and claims. Provisa can answer that in both directions because the model is one definition. The column editor's Check access (`POST /admin/masks/check`) runs that evaluation for a chosen set of roles.

### Benefits

- An ABAC column rule becomes an RBAC column restriction entry.
- A small role catalogue instead of one role per combination.
- One definition coordinating every region's rules.
- Least privilege and an exact audit record per request.

### Best practices

- Keep the role catalogue as small as the organisation allows.
- Inherit within one axis (seniority, clearance level). Compose across independent axes (role + region, role + department).
- Put the most specific mask entries first. An earlier entry wins even when the reader holds a later one.
- Check effective access with `POST /admin/masks/check` before deploying a combination in production.

## Column Permission Model

Each column has a permission model controlling read, write, and masking access per role.

### Three-Tier Visibility

| Tier | Condition | Result |
| ------ | ----------- | -------- |
| **Hidden** | Role not in `visible_to` | Column absent from schema and catalog |
| **Masked** | Role in `visible_to`; first mask entry it holds has a `mask`, or the column has masks and it holds none | Column visible, value replaced in output |
| **Unmasked** | Role in `visible_to`; first mask entry it holds has no `mask`, or the column has no masks | Full read access |

### Public columns

Every column has a `scope`, set in the model file, the admin API or the Tables page. Scope says how far beyond its table's domain a column reaches, and `visible_to` alone says who reads it. In every scope, an empty `visible_to` means no role. A table editor may narrow a column's scope. Widening it serves the column to more roles, so it takes the right a column restriction change takes. A column being registered is compared with `domain`, so registering it `public` is a widening. On a column carrying a sensitive tag, any change of scope takes the right to govern sensitive data. A refused change names the column and the right.

| Scope | Served to |
| ------- | ----------- |
| `domain` (the default) | Roles that reach the table's domain, as `visible_to` says. Outside the domain the column does not exist. |
| `listed` | The same roles. Every role in the organisation also sees the table's name and the column's name in the catalog, and nothing else about it. |
| `public` | The same roles, and also roles that do not reach the table's domain, as `visible_to` says. Every role in the organisation sees the names and descriptions. |

Publishing a column removes the domain condition for that column and nothing else:

- A role outside the domain is served the table with its public columns only. The table's other columns, and tables that publish nothing, stay out of its schema, its catalog and its SQL.
- The column's own `visible_to` still decides who: a public column restricted to one role is public to that role alone.
- Masks, row filters, row limits and the relationship guard apply as they do inside the domain. With no row filter for the role, the published columns are read unfiltered; a row filter on the table or its domain still applies.
- A relationship is served when both of its ends' columns are.
- A parameter column of an API table (a path or query argument) is not data and publishes nothing.

The rule is the same on every surface, because each one reads the role's compiled schema: GraphQL, SQL (HTTP, pgwire, Flight, JDBC), Cypher and Bolt, gRPC, REST and JSON:API, the Flight and MCP catalogs and the admin listings. A scope that is not one of the three values is refused when a column is saved.

### Write Restrictions

Reading a column is controlled by its column restriction (`visible_to`). The restriction is an allow-list, and one that lists no role means no role can read the column. Registering a table puts the registering role and your organization's default read roles in every column's `visible_to`. The default read roles are an organization setting, Viewer unless you choose others, and changing it never rewrites a column already registered. Writing is controlled per table by `write_grants`. A table holds no grants by default, so no role can write it.

A write restriction states what one role may write to one table by one operation (`insert`, `update` or `delete`):

| Field | Purpose |
| ------- | --------- |
| `columns` | The columns an `INSERT` may list or an `UPDATE` may set |
| `rows` | The rows an `UPDATE` or `DELETE` may touch (a SQL predicate) |
| `check` | What every row an `INSERT` writes, or an `UPDATE` leaves behind, must satisfy (a SQL predicate) |
| `presets` | Columns the grant sets itself, from a session variable, a literal or the time of the write. The statement may not supply them. |

Leave `rows` or `check` out and the grant takes the role's read row filter on the table, so a role writes the rows it reads. `"TRUE"` means every row.

One admission decides every write on every surface, in this order: the role holds the `write` right; it holds a grant for the operation on the table; each column the statement writes is in the grant; the presets are added; `rows` is ANDed into the `WHERE`; and `check` is evaluated on the new rows before anything is sent to the source. A refusal names the table, role and operation.

A write the restriction admits still needs the person's entitlement to the table and to every column it names, and is refused otherwise.

Wider statements need wider grants. `TRUNCATE` needs a `delete` grant over every row. `MERGE` needs an `insert` and an `update` grant over every row. `INSERT ... ON CONFLICT DO UPDATE` needs an `update` grant over every row with no presets. `COPY` needs an `insert` grant with no presets.

GraphQL offers each role a mutation field for exactly the operations it holds grants for, taking the grant's columns. A child role inherits its parent's grants, its own first. A meta role holds the fold of its members' grants: the union of columns, the OR of `rows` and `check`, and only the presets all members share. In the admin UI, a table's **Writes** section lists and edits its grants.

### Example

```yaml
tables:
  - source_id: hr-pg
    domain_id: people
    schema: public
    table: employees
    columns:
      - name: id
        visible_to: [hr, viewer]      # every role built on viewer can read
      - name: email
        visible_to: [admin, analyst, viewer]
        masks:
          - to: [admin]               # admin sees raw value (no mask)
          - mask: {type: regex, pattern: "(.).*@", replace: "$1***@"}  # every other reader sees it masked
      - name: salary
        visible_to: [admin, hr]
        masks:
          - to: [admin, hr]           # admin and hr see real value
          - mask: {type: constant, value: 0}  # every other reader sees 0
      - name: created_at
        visible_to: [hr, viewer]      # every role built on viewer can read
    write_grants:
      - role: admin
        operation: update
        columns: [email]
        rows: "TRUE"
      - role: hr
        operation: update
        columns: [salary]
      - role: hr
        operation: insert
        columns: [email, salary]
        presets:
          - {column: created_at, source: now}
```

In this example:

- `email`: admin sees `alice@example.com` and can update it on any row; analyst and viewer see `a***@example.com` and cannot write
- `salary`: admin and hr see the real value; hr can update it on the rows hr can read, because the grant states no `rows`; every other visible role sees `0`
- `created_at`: every role built on viewer can read it, no role supplies it, and an hr insert sets it to the time of the write

## Mutation Authorization

A registered mutation (remote GraphQL, OpenAPI, gRPC, Hasura) passes two checks. The role must hold the global `write` capability, and the command must be assigned to it by `visible_to`; an empty list assigns it to no role. A command has no `writable_by` list, and the configuration refuses one by name.

Whether something is a write is decided by its contract, not by what the caller says. A `SELECT` that calls a mutation-kind function is treated as a write and goes through the same two checks, so you can't run a mutation by disguising it as a read. Marking a mutation read-safe takes the `access_config` capability and is recorded as a governance decision. No request can opt out.

## Schema Visibility

Each role gets its own GraphQL schema. Tables appear only from the domains in its `domain_access` (`"*"` is all of them), and a column left out of `visible_to` for the role is left out of the SDL too. What the role can't read, it doesn't see.

## Row-Level Security (RLS)

A row filter is a `WHERE` predicate for one table and one role, added after compilation and before execution.

```yaml
rls_rules:
  - table_id: orders
    role_id: analyst
    filter: "region = current_setting('provisa.user_region')"
    description: Analysts read only their own region's orders.
```

The filter is ANDed into the query's `WHERE` clause, for reads and for `UPDATE` and `DELETE` alike.

### A rule's rights

Every rule holds one predicate and a set of `rights`, any of `R`, `U` and `D`, the three things that can be done to an existing row. A rule that states none is an `R` rule. A right is in at most one rule of a role on a table, a domain, a tag or an action, and a save that puts it in a second is refused, whatever route it came by. Two rules may share a predicate.

```yaml
rls_rules:
  - table_id: orders
    role_id: analyst
    rights: [U, D]
    filter: "owner_role IN (current_setting('provisa.acting_roles'))"
    description: Analysts update only the orders their own role owns.
```

A rule only narrows. The role's R or RW on the model is the ceiling, and RW includes create, which has no row to narrow. Each right resolves to one plain predicate, so a read is still a pushed-down filter. Reads compile `R` rules alone. A role's `U` rule is ANDed into its `UPDATE`, and its `D` rule into its `DELETE`, beside its write restriction. A `U` or `D` rule on a role with only R does nothing. A role with no rule for a right does that to every row its grant allows, so a `U` rule doesn't narrow a delete. A domain rule and a tag rule reach their tables as an `R` rule does, and a child role takes its parents' rules of the same right. An action's rows are only read, so an action's rule holds only `R`. A `TRUNCATE`, a `MERGE` and an `INSERT ... ON CONFLICT DO UPDATE` can't carry a `U` or `D` rule, so a role that has one is refused them by name.

Semantic objects are models too. The model tables of the meta domain and the ontology domain's `_terms` take `U` and `D` rules, and the model store applies them to every write of one, whatever route it came by: GraphQL, REST or MCP. The write is refused when a row it touches is outside the rule, and it writes nothing. A contract belongs to its product, so saving one is held to the rule on `data_products`. A rule's columns are the model's, and a column only its `*_meta` or `*_ontology` view holds is read from the view. Only a person is narrowed: a config load, a rebuild, a deployment and the scheduler have no acting person, and no rule holds them.

A data product is edited by an org admin, who holds `data_product_rw` with no `U` or `D` rule, or by its owner. Nobody writes a rule to own a product. Naming a role in a product's Owner field gives that role `data_product_rw` with `U` and `D` rules reading `owner_role IN (current_setting('provisa.acting_roles'))`, and a child of the role takes the same. These are worked out from the Owner fields, not stored, so Security doesn't show or edit them and the Owner field is how they change. A role that owns no product any more holds no grant. That's only the default. An org admin can give a role of its own `data_product_rw` with no rules, or with a rule on `domain_id`. A role holding `data_product_rw` that way keeps its grant and its own rules when it's named as an owner.

A filter reads the request through `current_setting('provisa.<name>')`. The request binds `user_id` from the signed-in identity, `role` from the acting role, `acting_roles` with the roles it acts as, and every scalar claim in the token, lower-cased with dashes turned into underscores. `provisa.user_id` is always the signed-in identity, and no claim can replace it.

A request can act as several roles, so `acting_roles` holds several values. Read it as one member of an `IN` list, `owner_role IN (current_setting('provisa.acting_roles'))`, and it expands to one value per role. Anywhere else it's the role ids joined by commas. It holds the roles acted as and their ancestors, so a rule naming an owner role admits a child of it.

Hasura's session variables keep their names. `X-Hasura-User-Id` is `hasura_user_id`, read from the token's `x-hasura-user-id` claim (at the top level or inside the Hasura claims object, such as `https://hasura.io/jwt/claims`) or from the member's recorded `hasura_user_id` attribute. So an imported Hasura filter on `X-Hasura-User-Id` reads `provisa.hasura_user_id`.

Underneath the request's values sit the role's configured `session_vars`, which the request overrides. A role that inherits takes its ancestors' constants under its own, the nearest role winning for each name. `user_id`, `role`, `acting_roles`, `region` and `org` come from the request or the node and can't be configured as constants. In unsecured mode an `x-provisa-session-<name>` header binds `<name>`. A variable bound nowhere is NULL, and a filter on it matches no rows.

A role constant works the other way round from a derived role. A derived role turns a value a member holds into a role. A role constant hands every request made as the role a value, which a row rule reads just as it reads a claim. The constant can be a `${env:NAME}` or `${secret:NAME}` reference, resolved by the same resolver as every other reference when a query uses it. The model keeps the reference, never the value, and a reference that resolves to nothing fails the query and names the constant. Once resolved, the value is part of the query: Provisa's own records of it are covered by central redaction, but a federated source's own logs are beyond Provisa's reach.

## Column-Level Masking

Masking is defined as an ordered list on each column. The first entry the reader holds decides what it sees.

| Mask Type | Supported column types | SQL expression |
| ----------- | ----------------------- | --------------- |
| `regex` | String (varchar, char, text) | `REGEXP_REPLACE(col, pattern, replace)` |
| `constant` | Any | Literal value (`NULL`, `0`, a custom string) |
| `truncate` | Date/Timestamp | `DATE_TRUNC(precision, col)` |

Each entry has a `to` list naming the readers it targets, and an optional `mask`. An entry with no `mask` means unmasked for those readers. The list's last entry may leave out `to`; it is for every other reader, and a list holds at most one such entry.

The mask expression is pushed into the SQL SELECT projection. The database returns the masked value; unmasked data never crosses the wire for masked roles. Masked columns are also blocked from `WHERE` and `HAVING` clauses (Layer 5 predicate guard) to prevent value inference through filtering.

**A mask covers every name of the column, not a related column.** A column read by its alias or its physical name is masked alike. A mask does not hide a key that an approved relationship joins to a column the role can see, because the join compares the real values, so the related column shows what the masked key holds. Mask the related column too, or don't approve the relationship for that role.

**No entry held means completely masked.** Once a column has any mask, a reader that holds no entry reads it completely masked: `****` for a text column, `NULL` for any other type. Unmasked is only ever given by an entry. To leave the readers a list does not name unmasked, end it with an entry that has no `to` and no `mask`, written out. A column with no masks is unaffected.

**An entry no reader can reach is refused.** A save of a mask list holding one is refused with `You have defined a mask that is not reachable: ` followed by the unreachable entries, each named by its roles. This holds for the admin UI, the admin API and a config load.

**Deny by order.** An earlier entry wins even when the reader also holds a later, more permissive one. To ensure contractors always see a masked salary regardless of their other roles, put the contractor entry before the unmasked entry. A role never loses what it inherits from its parent, but a mask entry placed earlier in the list applies first.

**Meta-roles.** A meta-role's chain includes every member's roles, their ancestors, and any named derived roles. An entry naming any member reaches the meta-role. An entry before it, held by another member, still applies first.

**Checking access.** `POST /admin/masks/check` accepts a mask list and an optional set of roles, and returns which entry applies for those roles plus any entries no reader can reach. Gated by `masking_config`.

```yaml
# email column: analyst+region__eu sees raw; every other reader sees it masked
masks:
  - to: [analyst+region__eu]          # composite: analyst AND in EU region
  - mask: {type: regex, pattern: "(.).*@", replace: "$1***@"}  # every other reader

# hire_date column: hr sees raw; every other reader sees the year only
masks:
  - to: [hr]
  - mask: {type: truncate, precision: year}
```

## Governing Action Responses

What a tracked function or a webhook returns is governed like a table's rows. Provisa binds the returned rows as a relation whose columns are the action's declared output: `output_columns` for a function, `inline_return_type` for a webhook, or the object properties of a function's array `return_schema`. That relation then goes through the same governance stage as any table read, over a VALUES CTE holding the rows, so row security, masking and visibility aren't reimplemented for actions.

Three rules apply, in the same order as for a table:

- **Row filter.** The role's RLS rule saved against the action by name (`upsertRlsRule` with `actionName`), or the action's domain rule when the action has none of its own. The predicate is checked against the contract when it's saved, as a table rule is.
- **Column restrictions.** A contract column that declares `visible_to` is dropped for any role the list leaves out. A column that declares none is part of the action's public shape and stays.
- **Masks.** A contract column carries `masks`, the same ordered list a table column carries.

Role inheritance resolves the chain for all three. If a response returns a column outside its declared contract, the call fails with a 502, so nothing passes through ungoverned. An action that declares no columns returns a scalar, which has nothing to bind, and comes back as it is. The admin test-invoke reports which filters, exclusions and masks applied, and the governed statement goes to the query audit log.

## Sampling

Every role gets a sample of the results, 100 rows by default, unless it holds the `full_results` capability. Set the size with `server.limits.default_row_limit` or the `PROVISA_DEFAULT_ROW_LIMIT` environment variable.

## Audit Logging

Every query that touches a domain asset is written to `query_audit_log`. The log belongs to the org. The platform's own registry of orgs, users and invitations holds no audit records. Each org's log is a table in that org's schema, in the store the org names for its record in each region it selects. An org that declares no regions keeps it in the deployment's control-plane database, beside its model.

A row records `tenant_id` (the org), `user_id`, `role_id`, a SHA-256 hash of the query text, the query text itself (encrypted), `table_ids` and `table_names`, `source`, `status_code`, `duration_ms`, the route and row count, what was enforced on the statement, and `logged_at`. The text is encrypted with the org's key if the org has set one, and with the deployment's key otherwise. A deployment with no encryption provider stores it unencrypted. Either way it never appears in the queryable ops tables, and it's decrypted only for authorized admin reads.

The log is append-only in the database itself, where PostgreSQL rules turn `DELETE` and `UPDATE` on `query_audit_log` into no-ops. Two indexes, `(tenant_id, logged_at)` and `(user_id, logged_at)`, keep org-wide and per-user compliance queries over a time range fast.

### When a record cannot be saved

The setting `audit.failure_level` says what a statement does when its audit record cannot be saved. It is on the settings page's Security card, in the settings API, and in the config file as `audit.failure_level` (`PROVISA_AUDIT_FAILURE_LEVEL` in the environment). Only a platform administrator can change it. Each change made there is recorded in the administrative trail, and so is a change of the level that comes from the security mode or from an uploaded configuration.

| | Best effort (the default) | Guaranteed |
|---|---|---|
| When the record is made | When the statement finishes, in memory. A background writer saves it, usually within a twentieth of a second. | Before the statement runs. Who, what and when are saved, and the request waits for that. The outcome (status, rows, duration) follows in the background. |
| The audit store is down | Statements keep running. Up to 10,000 records of each organization's log wait in each worker's memory, and later ones are dropped and counted. | Statements are refused at once with the error `query.audit_unavailable`. They run again once the store is back. |
| How you find out | An error in the server's log, the metric `provisa.audit.records_dropped`, and a warning in `/health` and on the admin overview. When the store is back, the log gets a gap entry: when the gap began and ended, and how many records are missing. | An error in the server's log, the metric `provisa.audit.statements_refused`, and a warning in `/health` and on the admin overview. |
| A server is stopped or restarted in order | Provisa writes what is in memory first. If the store is still down, the count of missing records and any unsaved denials are kept in the server's data folder. They are written after the restart, once the organization is in use. | The same, for outcomes that could not be saved. A start is never waiting in memory for a statement that ran. |
| A server process is killed | The records still in memory are lost, and so is its count of dropped records. No gap entry says so. | Every statement that ran is in the log. One whose outcome was not saved reads "outcome unknown". |

Both levels cover reads, writes, each statement of a request that holds several, and answers given from the cache, on every protocol.

Guaranteed adds the time of one commit to every statement. Statements that arrive together share a commit. When the store hangs instead of failing, the first statements wait up to 6 seconds before they are refused, and later ones are refused at once. Provisa asks a store that is down once a second whether it takes records again, and the warning clears when it does. Each organization's store is judged apart, so one that is stuck refuses its own organization's statements only. Outcomes, denials and gap entries are apart in the same way: each organization's log has its own queue and its own background writer. A call to a store that never answers is ended after 30 seconds, with its connection, and tried again. If it was ended as it committed, Provisa first asks the store whether the commit was made, so no record is saved twice. Until the store has ended that commit, nothing further is written to that log.

A record also names its environment's stage, which the control plane holds. A log that a region keeps in a store of its own therefore needs the control plane too. While the control plane is away, its records wait, and are dropped and counted, as when the store itself is down.

Saved means committed in the database that holds the org's audit log. A committed record is as durable as that database is set up to be: a PostgreSQL server with `synchronous_commit` off, or a replica promoted before it had the commit, can lose it.

At Guaranteed the log holds a statement in two rows that share an id: its start in `query_audit_start`, and its outcome in `query_audit_log`. Neither row is ever changed, so the log stays append-only. The ops tables `query_audit_log` and `queries` join them for you. Their `outcome` column says `recorded`, or `unknown` for a statement whose outcome is not in the log: it is still running, or its process ended first. Gap entries are in the ops table `query_audit_gap`.

A few statements can be in the log without having run. When a request gives up while its start is being saved, the outcome is the refusal, with status 503. When a request gives up before that, the log has no start. A request can also fail between its start and the source. Such a start has an outcome when Provisa could say how it ended, and reads `unknown` otherwise. So does one whose commit the store never confirmed.

High security mode means Guaranteed. The level is Guaranteed there when none was set, and an explicit Best effort is refused. Guaranteed needs the query audit log on, so turning `audit.query_log` off is refused while the level is Guaranteed. The same check applies on every page and in an uploaded configuration. The mode changes at a restart and the level at once, so High security never runs at Best effort in between. That holds in a fleet too: a server that still runs in High stays at Guaranteed until it restarts, whatever has been saved since. To leave it when the level is set to Guaranteed, change the mode, restart, and then lower the level.

Denials, and the engine SQL an administrator runs, are never dropped at either level. While the queue is full their request waits. If it then fails, the record is counted in the gap entry, so the log says that something is missing. Those still in memory when a server stops with the store down are kept whole in the server's data folder and written to the log later, so no gap entry counts them. At Guaranteed an administrator's engine SQL is recorded before it runs, like any other statement, and its outcome waits for nothing. Provisa's usage counts are kept apart from the log. A failure to save them stops no statement.

### What a stopping server keeps

A server that stops in order while an audit store is down keeps two things in the `audit-gaps` folder of its data folder: the count of missing records, and the denials it could not save. A denial is kept as the row the log would hold. Its text is redacted, and encrypted with the same key as the log's. A deployment with no encryption provider keeps the text unencrypted there, as its log does. The files can be read only by the account the server runs as.

The files are written as soon as the server is told to stop, before any step that needs a database, and every half second after that while the records change. That holds even if a database is down or hangs, or if an open request or subscription holds the stop up. If the server is killed while it waits, records made since the last write are lost.

While it waits for open requests, a stopping server can still take statements. It holds no more of their records in memory than usual: statements beyond that are counted as missing, and denials wait for room as they do while the queue is full. Open requests and subscriptions have 10 seconds to finish, or 5 seconds in a hosted sandbox. Those still open then are cut off, so the server can save its records and end before Kubernetes kills it.

A denial is counted as missing until its text is encrypted. If the organization's key service does not answer, the denial stays in the count. Other organizations' records are kept all the same, and the stop still ends.

Any server that uses the same folder picks the files up, when it starts and every few seconds after that. A file is taken only once the server that wrote it has ended, and by one server. If a store comes back while servers are running, no restart is needed. A file kept by an older version is entered too, and one kept by a newer version waits for a server of that version.

`/health` and the admin overview show a warning when kept records need attention. The server's log gives the reason:

- The folder cannot be read, or nothing can be written there because it is read-only or full. Provisa tries this when it starts and every few seconds after that.
- A lock file (`.lock`) can't be opened, for example because another account made it. The other files are entered all the same.
- A file is damaged, or its writing was cut off. It is renamed to end in `.damaged`. The warning stays until you move the file away.
- A file belongs to an organization that this server does not serve. It is entered when the organization is next used.

If a person's account was removed after a denial was made, the denial is entered under the same `deleted-user-` token as the rest of their records. Both times are taken from the control database's clock, so a server whose clock is off changes nothing. If the time of a denial by that clock isn't known, it gets the token. When the file is entered, any other record of theirs that the stopped server saved after the removal gets the token too.

A removal also reaches files that still wait: servers that use the folder replace the person's id in them, usually within a minute or two. It does not reach a file in a folder that no running server uses, one kept by a newer version than the servers run, or one renamed to end in `.damaged`; such a file holds the id until a server enters it or you delete it.

A record that is still in a server's memory when the account is removed is saved under the token. One that was being saved at that moment gets the token a few seconds later.

A server killed during its stop can leave a gap entry that counts a few records too many: those saved after the count was last kept. So can a server whose last commit the store never confirmed. A denial is entered once even then: before a commit is asked for the file names its transaction, and nothing in the file is entered until the store has ended it. A server killed while it writes the file for the first time leaves a file that is cut off, and what it would have counted is not known.

On Kubernetes a pod's own disk goes with the pod. The Helm chart therefore puts the folder on a persistent volume (`provisa.auditGaps.volume`), on by default because the query audit log is. With one API replica the volume is `ReadWriteOnce`, which any storage class gives. With several, the default, it is `ReadWriteMany` and needs storage that supports file locks between nodes, such as NFSv4. If your cluster has no such storage class, name a claim or turn the volume off. With it off, a pod replaced while the store is down loses the count and the unsaved denials.

When an organization or environment is deleted, records still waiting for its log are dropped. The server's log says so once for each server, with how many.

### Keeping the log

Rows are kept for good. Provisa has no retention setting and never purges the log, and since `DELETE` does nothing, clearing old rows means an operator dropping or archiving the tables' data outside Provisa.

The log is two tables, `query_audit_log` and `query_audit_start`. At Guaranteed every statement has a row in each, so the log grows about twice as fast. Archive both together, and match their rows by `id`. If you archive `query_audit_log` alone, every statement whose start stays behind reads "outcome unknown" in the reports.

## Redaction

What Provisa records about its own work, and every error text it sends a client, passes through one list of redaction rules before it is written anywhere. In Provisa's logs, spans and audit trail, text a rule matches is replaced with `[REDACTED:<rule>]`, naming the rule that matched. A client receives the bare marker `[REDACTED]`. It names no rule and no variable, so you can't learn which secret a word you sent matches.

The list has four parts:

- **Built-in patterns.** Card numbers that pass the Luhn check, US Social Security numbers, bearer tokens, Provisa access tokens, AWS, GCP, Azure, GitHub and Slack keys, signed web tokens, signed storage addresses, private keys, and whatever stands where a credential does (below). These are a starter set, not a guarantee.
- **The deployment's rules**, which apply in every organization. Changing them takes the `platform_settings` right.
- **The organization's own rules.** Changing them takes the `org_settings` right.
- **The automatic rule** over the organization's secrets: every value Provisa's own store holds for the organization, every `${secret:NAME}` the organization's model and settings name (on any secrets backend), and each `${secret:…}` or `${user:…}` value from the moment it is first resolved. No rule has to name these.

A rule is either a named regular expression or a named `${secret:NAME}` / `${env:NAME}` reference, which matches the value the reference resolves to. A reference that does not resolve is logged at `ERROR` by name and shown as unresolved; the other rules still apply. Values shorter than four characters are not matched.

How a credential is replaced depends on what it is. Provisa decides this once, when it first holds the value:

- **A long random value** is replaced wherever its text appears as a whole word, in quoted and encoded forms too.
- **A guessable value** is replaced only where a credential stands. A value is guessable when it has fewer than eight characters, is made only of common words (`harvest`, `postgres`, `correct-horse-battery`), is made only of digits, or equals its own user name. Elsewhere that word stays as it was typed, so a password of `postgres` does not blank every mention of the `postgres` user or database.

A value Provisa can't be sure is guessable, such as a word with a number after it, is treated as random.

A credential stands after the name of a password or secret field (`password=`, `"client_secret": "…"`, `PASSWORD '…'`), in the user part of an address (`postgresql://user:…@host`) and in a Basic authorization value. Whatever is there is replaced under the rule name `credential_field`, whether or not Provisa holds that value. An error message therefore can't be used to test a guess: `password=harvest` reads `password=[REDACTED]` in every case. A reference such as `${env:NAME}` stays readable there.

Use long random passwords. A guessable one that a source's error repeats outside those positions is shown.

A rule of your own that names a secret (`${secret:NAME}`) replaces that secret's value wherever it appears, a guessable one included.

The audit log keeps each statement readable. In a SQL statement only a value that stands where a credential does is replaced: a string literal, or a double-quoted value after a credential's field and a join (`password = "x"`), which MySQL reads as a string. Held random values and the built-in patterns are replaced inside literals too. No comment or quote in a statement can hide the tables and columns it read. Log lines, error messages and span attributes that carry SQL are read by the same reader, so each hides what the audit row hides; a statement with a quote or a comment that never closes is also read with each quote taken as it comes, and a credential's quoted value is hidden in every reading.

A SQL statement's credential is hidden where the statement names its position: after a keyword or an option key (`PASSWORD`, `IDENTIFIED BY`, `SECRET`, a dotted setting such as `fs.azure.account.key.<account>.dfs.core.windows.net` with a credential word in any part), after a connection-string or address key, in a Trino catalog property whose name holds a credential word (`bigquery.credentials-key`), and in a table function argument that the function's documented signature makes the credential (ClickHouse `s3` and `remote`, `postgresql`, `mysql` and `mongodb`). A statement inside a `DO` body or an `EXECUTE` string is read the same way, whatever the body's quoting.

A value that is a credential only because of its place in an argument list or a `VALUES` row is not hidden. This is a stated limit. Examples are the key passed to `crypt` or `pgp_sym_encrypt`, a password inserted with `INSERT ... VALUES`, and the arguments of `sp_addlinkedsrvlogin` and `sp_password`. Keep such values out of statement text: bind them as parameters, or reference a secret.

A statement that is valid PostgreSQL, with every quote and comment closed, is kept as PostgreSQL reads it. Text that PostgreSQL reads as inside a string or a comment is not a credential position in the audit row, even where a log line's reader of plain text would hide it. This is a stated limit. It has one exception: a double-quoted value compared with a credential's field is hidden in every comparison form, as a single-quoted one is, though PostgreSQL reads it as a name. That covers `password = "x"`, each value of `password IN ("a", "x")`, both bounds of `password BETWEEN "a" AND "x"`, and a string written next to the value, as in `password = 'a' "x"`.

A credential that your organization's own store or source signs in with is matched only in your organization's text. Only the logins Provisa opens its own control planes with are matched in every organization's text. A caller that has signed in to no organization has its errors redacted with the deployment's values only, and a request that fails validation (HTTP 422) is answered without the input it sent.

In a sandbox, and on a server of many organizations, your organization's rules cannot use `${env:NAME}`. Saving one is refused with `redaction.server_reference`. Use `${secret:NAME}` from your organization's vault instead. The deployment's own organization keeps `${env:NAME}`.

Your organization's patterns are checked when you save them. Provisa refuses a pattern that uses a back reference, lookaround, an atomic group, a possessive repeat or a conditional (`redaction.pattern_unsupported`). It also refuses one that nests a repeat inside an unbounded repeat, or puts alternatives that can begin with the same character inside an unbounded repeat (`redaction.pattern_backtracks`). A pattern that compiles too large is refused with `redaction.pattern_too_large`. The deployment's rules keep the full regular-expression syntax.

At run time, your patterns go through a matcher that never backtracks. Each search has a step limit that grows with the length of the text. Should a pattern exceed it, the whole text is withheld and replaced by that rule's marker. Provisa logs the rule by name at `ERROR`, once, and `GET /admin/redaction` lists it under `exceeded`. One organization's pattern therefore can't stall the writing of another organization's records.

Provisa is not responsible for knowing every sensitive format. The built-ins cover common shapes; an organization adds patterns for its own formats, such as employee numbers, account identifiers or internal hostnames. Redaction is best effort: a value written in a shape no rule describes passes through.

The rules are on the **Org Secrets** page, under **Redaction rules**. The page lists the built-ins, the deployment's rules (editable with `platform_settings`), the organization's rules, the automatic rule's secrets by name only, and any reference that does not resolve. The rules are loaded when the server starts and when an organization's runtime is built, and reloaded when the model or the settings change and when an organization secret is stored or removed.

The list applies at every exit Provisa writes:

- every span, as one redacted copy handed to every exporter, and the recent-spans view;
- every log record in Provisa's OpenTelemetry log pipeline, and every line a logging handler writes, standard output and container logs included;
- the audit log's query text, before it is hashed and encrypted, so neither the text nor its hash discloses a matched value; and the administrative trail's detail;
- the error messages a client receives over HTTP, pgwire, gRPC, Arrow Flight, MCP and Bolt. An error inside a successful answer, such as a GraphQL `errors` list in a 200 response or a subscription's last frame, is redacted the same way as one in a 400 response;
- the text Provisa sends a model, such as a prompt or an embedding input, which carries the bare marker.

Your organization's rules apply only to text your organization produced: its spans, log records, audit entries and administrative trail, and what its requests send to clients and models. Some records come from no organization, such as a line written at startup. Those get the built-in patterns, the deployment's rules and every secret value Provisa holds, so no secret is written out for lack of an organization. Another organization's secrets are never matched in your organization's text, including while your own rules are still loading. Two errors are passed through unredacted: an HTTP error body larger than 1 MiB, and the error of an Arrow Flight stream that fails after it has started sending.

A federated source keeps its own logs, which Provisa does not write and cannot reach. Records a source makes of the statements Provisa sends it are that source's to protect.

## Statistics over MCP

The MCP statistics tools (`describe`, `correlate`, `regress`, `compare`, `forecast`) run the SQL an MCP client defines through the governed pipeline as the client's role, so row rules, masks and redaction apply to what they analyze. Stats tools return only results, so the rows behind an analysis never enter the model's context. That is data minimization by default.

Access control is what limits what AI can learn. To keep identities out of its reach, name the role it acts as only in the restrictions of columns that identify no one; a role that can read a column can aggregate it, and aggregates over small groups can still identify individuals.

## Sensitive-column coverage

The `sensitive_coverage` view in the meta domain lists every sensitive column of the organization with the fake and synthetic rule it declares and a status: `covered`, `no_fake`, or `inadequate` when one of Provisa's adequacy checks failed. The checks look for a fake that leaves real values unchanged, a fake whose kind does not fit what the column holds, and a fake or rule that reads another sensitive column's real value. A data steward sees the columns with no fake in each environment's detail, and a Test (fake) environment refuses to serve data until every sensitive column has one. The checks and the view are described in [Building test environments](test-data.md#coverage-and-adequacy-checks).

## Judgments under review

Governance choices rest on judgment, and judgment can be wrong or go out of date when the facts it rested on change. Every governance judgment can carry a **why**: a tag on an object, a column's fake and synthetic rule, a mask entry, a row rule and a write restriction. A why holds the reason relied on, the purpose, the named bases cited and a review-by date, all optional. On a tag assignment the reason is the assignment's own `reason`; on a row rule the purpose is its required description. Provisa records who made the decision, when, and the profile evidence it was made on: the table's latest profile run and a digest of it. It records them at each save that changes the decision or its why. A save that leaves the why out keeps the stored one, and a model file carries each why in a `why:` block.

**Named bases** are the context the data cannot show: a regulation, a policy, a strategy. A judgment cites them by id from a short list (`/admin/judgments/bases`). A holder of `access_config` declares a basis changed with a note, and every judgment citing it that was decided earlier is dated at once.

The review runs every hour for each organization, at the end of each profile run for the profiled table, and at once when a basis is declared changed. It puts what it finds in one queue:

| Category | Found when |
|---|---|
| Wrong | an adequacy check on a sensitive column's fake fails, or a sensitive column's synthetic rule copies real values |
| Dated by data | the profile drifted on the decided column (the profiler's own thresholds), its plausible type, family or data type changed, a column was added to the table, the decided column was removed or retyped, or the decider is no longer a member |
| Dated by context | a cited basis was declared changed after the decision, the review-by date has come, or a tag assignment's `expires_on` has passed |
| Undecided | a sensitive column has no fake, or a column was added to a table that has a sensitive tag or a fake |
| Worth a look | a source credential is stored as a value, not a reference; a Test environment's source reads prod's connection; no authentication is configured; the bootstrap administrator is unclaimed; a listener serves without TLS; a role or source reaches every domain; an expired tag assignment is still in force |

The last category is only observed. Nothing in the review refuses anything. `GET /admin/judgments/findings` lists the open findings a caller may see; a finding on a sensitive column needs `sensitive_data`, and any other needs `view_governance`. *Reaffirm* (`POST /admin/judgments/findings/{id}/reaffirm`) records the judgment again with today's evidence and needs the right that edits the decision. A posture finding is dismissed with a note (`.../dismiss`, `access_config`). A finding the review no longer sees is cleared. For audit evidence, the `judgment_review` view in the ops domain joins every finding to its judgment's why and is queried under role and domain access.

## Rate Limiting

You set per-role limits in `provisa.yaml`: requests per second, concurrent SSE subscriptions and concurrent Arrow Flight streams. They're checked at the API, before anything is compiled or run, and a request over the limit gets HTTP 429 with a `Retry-After` header.

Natural-language queries (`POST /query/nl`) have a limit of their own, `nl.rate_limit`, in requests per minute per role. A request over it is turned away before any LLM call is made.

The counts live in Redis (`cache.redis_url`) as sliding windows, with nothing held per instance, so a limit holds however many Provisa instances you run.

## Query Complexity Limit

A rate limit caps how many requests a role sends. The complexity limit caps what one statement may ask for.

Every statement has a complexity score: the relations it reads, its joins, the columns it selects (a `*` counts as the columns it stands for), and the queries nested inside it. A relation read from a remote API source (OpenAPI, remote GraphQL, remote gRPC) counts as 10, because each read spends a budget the remote system sets for everyone using that source.

The limit is `max_query_complexity` in a role's `rate_limit`. The org-wide setting `limits.max_query_complexity` is a ceiling for every role. A role may set a lower limit, and a higher one has no effect. Neither is set by default.

```yaml
roles:
  - id: analyst
    rate_limit:
      max_query_complexity: 200
```

The score is measured after a request is parsed and before it is governed or run, so one limit holds on every interface a statement can arrive on: GraphQL, SQL over HTTP, pgwire, Arrow Flight, gRPC, Cypher, JSON:API and MCP. A statement over the limit is refused with its score, the limit and what it asked for. HTTP interfaces answer 413. The refusal is recorded as a policy denial.

## Authentication

Pluggable auth providers:

| Provider | Credential | Use Case |
| ---------- | ----------- | ---------- |
| `none` | X-Provisa-Role header | Development only |
| `basic` | Local accounts (bcrypt) + session JWT | Self-contained deployments |
| `firebase` | Firebase ID token | Production |
| `keycloak` | Keycloak JWT | Enterprise |
| `oauth` / `oidc` | OIDC JWT | PingFed, Okta, Azure AD, Auth0 |
| `ldap` | Directory username and password (LDAP or Active Directory) | Enterprise directories |
| `saml` | SAML 2.0 signed assertion, then a session JWT | Enterprise single sign-on |
| `simple` | bcrypt + JWT | Testing |

`ldap` signs a user in by search-then-bind: Provisa binds as a service account, finds the one entry the username names, then binds as that entry with the presented password, so the directory checks it. The user's groups become their roles. The account and its groups are read again each time a session token comes back, so a user removed from the directory, or from a group, loses that access before the token expires. `ldaps://` and StartTLS are both supported.

`saml` is SP-initiated Web Browser SSO. The response's XML signature is verified against the identity provider's metadata, and claims are read only from the signed element. Issuer, Audience, the ACS URL, expiry and `InResponseTo` are all checked. Unsolicited (IdP-initiated) responses, encrypted assertions, documents with a DOCTYPE, multiple assertions and SHA-1 signatures are refused. A SAML session is not checked again with the identity provider: a user removed there keeps access until the session token expires.

Role mapping: identity claims → Provisa role via configurable rules. The `assignments_source` field controls where role assignments come from: `claims` reads them from JWT token claims (default), `provisa` reads them from Provisa's internal assignment store. A multi-tenant deployment (`multitenancy: true`) grants roles itself, per org, so it must use `assignments_source: provisa`. With `claims` it does not start, and a settings change that would produce that combination is refused. A single-tenant deployment may use either.

A superuser configured in `provisa.yaml` (username plus a password from an env secret) always receives the admin role and all capabilities regardless of the configured provider, a bootstrap path for initial setup.

### When a change takes hold

Taking away a role grant, a membership, an account or a personal access token holds for every new request within 5 seconds of the save. So does a change that gives access. It is the same on every surface, worker and instance, and no setting changes it.

- **Requests already running** finish under the rights they began with.
- **Open pgwire and Bolt connections** are checked before each statement. A connection whose roles changed goes on with the ones its user now holds, and keeps its prepared statements. A result or cursor it was still reading ends with an error that says so; run the statement again. A connection whose account, token, membership or named role is gone is closed with "not permitted".
- **A result fetched in parts** is checked again when a later request asks for more rows (a pgwire `Execute` after a `Sync`, a `FETCH` from a cursor).
- **Running subscriptions and Kafka sinks** check their owner's access every 30 seconds.
- **A worker that cannot reach the control plane** for 5 seconds refuses requests until it can. An open connection is told to try again and stays open. It is told the same while its worker loads a role created moments ago.
- **A grant or token with an expiry** ends at that instant. An open pgwire or Bolt connection that signed in with a token (a personal access token, a Provisa session token or an identity provider's) is closed at its next statement after the token expires, and the error says it expired. A password has no expiry.

A role's own definition and its row filters are part of the model. A change to them applies when each worker loads the model, within the [settings reload interval](environments.md#changing-the-model-of-a-running-server).

Accounts at an external identity provider are that provider's. Disabling one there stops the next sign-in. What happens to a pgwire or Bolt connection already open depends on whether Provisa can ask the provider again:

- **LDAP and Firebase accounts, and groups from `auth.directory`,** are read again by the first statement once 5 seconds have passed since the last read. The connection then holds what a new sign-in would be given: its roles, entitlement lists and attributes. If the account was removed or disabled, the connection is closed. For LDAP, Provisa reads whether an account is disabled from its entry: `userAccountControl` in Active Directory (`msDS-UserAccountDisabled` in its Lightweight Directory Services), `nsAccountLock` in 389 Directory Server and FreeIPA, `pwdAccountLockedTime` set to `000001010000Z` in OpenLDAP, and `loginDisabled` in eDirectory. The service account must be able to read that attribute; in Active Directory, while it can't read `userAccountControl`, a connection's statements are refused, and so is every request of a browser session (HTTP 503). An account that has expired, or is locked for a time after wrong passwords, is refused at its next sign-in and keeps the connections it has.
- **A Firebase token carrying a claim that the account does not have, or has with another value,** closes the connection, and the error says to sign in again. This holds for custom claims and for the profile: name, email address and whether it is verified, picture and phone number. Changing a claim on the account, or changing your name or address, therefore means signing in again. Put roles, lists and attributes in the [account's custom claims](sources.md#authentication).
- **Other OIDC, OAuth and SAML sign-ins** can't be asked again. A connection or a session token works until its token expires. To stop either sooner, remove the user's membership or grants in Provisa.

### Surfaces and credentials

Every surface signs callers in through the same provider, so a credential that works on one works on all of them, wherever the protocol has a place to carry it.

| Surface | Password | Provider token | Personal access token | Client certificate (mTLS) |
| --------- | ---------- | ---------------- | ----------------------- | --------------------------- |
| HTTP (REST, JSON:API, GraphQL) | `Authorization: Basic` | `Authorization: Bearer` | `Authorization: Bearer` | via terminating proxy |
| pgwire | password field (cleartext or SCRAM) | password field, OIDC deployments | password field | yes |
| Bolt | `basic` scheme | `bearer` scheme | `bearer` scheme | yes |
| Arrow Flight | — | `token` in the ticket payload; `authorization: Bearer` call header on `list_flights`, `get_flight_info`, `get_schema` and every Flight SQL call; the handshake takes no credential | same | yes |
| gRPC | — | `authorization` metadata | `authorization` metadata | yes |
| Airport (DuckDB `airport` extension, opt-in) | — | `authorization: Bearer` (the secret's `auth_token`) | same | — |
| MCP | — | `Authorization: Bearer` | `Authorization: Bearer` | via terminating proxy |

The DuckDB `airport` extension can only send the bearer `auth_token` of its secret. A DuckDB client puts a provider token or a personal access token there and acts as the role its identity resolves to. Any client that can set call headers may ask for one of its roles, or a comma-separated set of them, in `x-provisa-role`.

Every surface tells you which kind of refusal you got. A missing, rejected or unusable credential is an authentication refusal: HTTP 401, gRPC `UNAUTHENTICATED`, Arrow Flight and Airport `Unauthenticated`. A valid credential asking to act as a role its identity doesn't hold is an authorization refusal, and it names the role: HTTP 403, gRPC `PERMISSION_DENIED`, Arrow Flight and Airport `Unauthorized`. One exception comes from the Arrow client library, not the server. When Flight's `get_schema` is refused, a Python client sees a generic Arrow error that carries the server's reason but not the kind; `list_flights`, `get_flight_info` and `do_get` do deliver the kind.

A `—` in the table means the protocol has no username field to pair a password with, and the token forms cover it. pgwire is the opposite case. Its startup packet has one secret field and no scheme, so the secret itself decides the method: a personal access token is recognized by its prefix, the secret is read as a bearer token when the configured provider issues tokens, and anything else is a password. That choice is made once, and a credential the chosen validator refuses isn't tried against another.

### Personal access tokens

A personal access token is a long-lived bearer secret you mint for a client that can't do an interactive login: a script, a BI tool, a driver. It carries its own org and its scopes, the roles it may act as, and every surface checks it with the same validator, so no surface needs to know what one is. It acts only as a scope its owner still holds: with no role named it acts as the first of them, and naming any other role is refused like any role not held.

On the wire it is `provisa_pat_` followed by 43 URL-safe base64 characters. The prefix is what sends a presented secret to the token store instead of the identity provider, and it makes a leaked token easy to find in logs and repositories.

Only the SHA-256 of the secret is stored. You see the secret once, when it's created, and it can't be recovered afterwards; the list of your tokens shows a display prefix and dates, never a working credential. You mint, list and revoke your own tokens with `POST /auth/tokens`, `GET /auth/tokens` and `DELETE /auth/tokens/{token_hash}`, or in the tokens section of your profile in the admin UI.

A valid token resolves to its owner's account, with user id, email and display name, so an audit row or usage report written under a token names the person rather than the credential. Which of their tokens acted is recorded separately, in `raw_claims["token_name"]`. A token can carry an expiry, after which it's refused, and removing a user's membership revokes their tokens with it.

With an external identity provider, a token also follows its owner's sign-in. Under LDAP and Firebase, Provisa looks the account up again when the token is used. Under Firebase, if the account's entitlement lists have gained an entry since the last sign-in, the token is refused until its owner signs in again. OIDC, OAuth, Keycloak and SAML can't be asked, so the token uses the roles and entitlement lists of its owner's latest sign-in. Once that sign-in expires, the token is refused until the owner signs in again, which can stop an unattended script. To avoid that, have Provisa hold the roles (`assignments_source: provisa`), leave entitlement lists out of the sign-in, and check that the provider's token carries its issue time (`iat`). The token then works until it expires or is revoked, or its owner loses the role.

**Upgrading from 0.1.0-alpha.521 or earlier.** Those releases didn't record sign-ins. After the upgrade, a token whose owner's account is at an external identity provider is refused until that owner signs in once. Ask token owners to sign in before their scripts next run.

### SCRAM-SHA-256 on pgwire

Under the `basic` provider, setting `auth.scram: true` makes pgwire advertise SASL (authentication code 10) with the `SCRAM-SHA-256` mechanism, so a password is proved rather than sent. Channel binding (`SCRAM-SHA-256-PLUS`) is not offered.

SCRAM needs an RFC 5802 verifier, which cannot be derived from a bcrypt hash. A verifier is written whenever a password passes through in plaintext (signup, login, password change, admin reset) so a deployment that turns SCRAM on collects verifiers as its users next authenticate, and each user's first SCRAM connection follows their next password entry. A user with no verifier yet is answered with a mock exchange indistinguishable from a real one, so the wire does not reveal who has migrated.

### Mutual TLS

Client-certificate verification moves the first check to the TLS handshake, so a caller without a certificate signed by the deployment's CA never reaches the credential layer. It is available on pgwire, Bolt, gRPC and Arrow Flight, the four transports that terminate their own TLS.

| Variable | Meaning |
| ---------- | --------- |
| `PROVISA_MTLS_CLIENT_CA` | PEM bundle of the CA(s) permitted to sign client certificates |
| `PROVISA_MTLS_MODE` | `required` (the default once a CA is set) or `optional` |
| `PROVISA_MTLS_BIND_PRINCIPAL` | When true, the certificate's common name must equal the username the connection then authenticates as |

Per-protocol overrides follow the same naming as the TLS settings. Nothing is inferred. A mode set without a CA refuses to start, and an unrecognized mode refuses to start rather than being read as the safest neighbour. A deployment that believes it requires client certificates and does not is worse off than one that fails to start.

### TLS versions

Every listener Provisa terminates (the HTTP API and UI, pgwire, Bolt, MCP, gRPC and Arrow Flight) accepts TLS 1.2 and TLS 1.3, and refuses TLS 1.0 and 1.1. Provisa sets no protocol version or cipher list of its own. The pgwire and Bolt listeners use Python's `ssl` server defaults (minimum TLS 1.2). gRPC and Arrow Flight use gRPC's defaults (minimum TLS 1.2). The versions are not configurable.

**TLS 1.2 clients of the HTTP listener.** The HTTP API and UI are served by a compiled listener. It accepts a TLS 1.2 client that offers an ECDHE suite with AES-GCM or ChaCha20-Poly1305, and refuses one that offers only DHE or CBC cipher suites. TLS 1.3 clients are unaffected, and so are the other listeners. On Windows the HTTP listener uses Python's `ssl` defaults too.

### Login throttling

Password guessing is protocol-independent, because the same account can be hammered over HTTP, pgwire and Bolt. The counter therefore lives at the credential-validation layer, so a lockout earned anywhere is enforced everywhere.

It is on by default (five failures in five minutes locks the subject out for fifteen minutes) and is tuned under `auth.login_throttle`. A locked-out subject is refused before the credential is checked at all, and a successful authentication clears that subject's history.

The key is the principal the protocol carries. A bearer-only surface carries no principal, so the key is a digest of the credential itself; what that stops is one bad token being replayed without limit. The store is per process, so a deployment running several API workers allows up to `max_attempts` per worker. The throttle is a brake on guessing, not a distributed quota.

### Role probing

Naming a role the caller does not hold is treated as a detected security event of high severity, on every surface: the HTTP API, MCP, pgwire, Bolt, Arrow Flight, the airport Flight service and gRPC. A legitimate client names the roles it was given; one that names another is either broken or probing.

The request is refused. The caller is told only "not permitted", nothing about whether the role exists, and the connection or session ends where there is one: the pgwire connection, the Bolt session, the gRPC call, the MCP session. The exception is the HTTP API with any credential but a personal access token, because the browser presents its session or its identity provider's token there, so the refusal keeps naming the role.

What else happens depends on the credential and the transport:

| Credential | Transport | Suspended |
|---|---|---|
| A demo sandbox visitor's token | the HTTP API | nothing |
| Personal access token | any | the token |
| Token signed by an external identity provider | MCP, pgwire, Bolt, Flight, gRPC | the principal's token access to the org |
| Token signed by an external identity provider | the HTTP API | nothing |
| A session or password this deployment checks | any | nothing |
| A local MCP session (no bearer) | MCP | nothing; the event goes to the operator's log |

The HTTP API is the exception because the browser presents the same bearer token an API client would, so the server cannot tell them apart, and a tab still naming a role the user has since lost (after an administrator changes their roles, or an org switch) is routine. MCP and the other transports are never a browser session. There the event is refused, recorded and notified like any other, and only the suspension is withheld. A demo sandbox visitor's token is a personal access token, but it is the visitor's browser tab's only credential, so on the HTTP API it is treated as a session is: refused and recorded, never suspended.

A suspended token is refused as a revoked one is. A principal whose token access is suspended is refused on MCP, pgwire, Bolt, Flight and gRPC in that org, and can still sign in to the UI. Only an administrator lifts a suspension; nothing lifts it on a timer. Team → Suspended access lists each suspension with the event behind it and lifts it (`GET /admin/orgs/{org}/suspensions`, `POST /admin/orgs/{org}/suspensions/lift`).

Each event is written to the org's admin trail (action `security.role_probe`) with the principal, the credential id, the client address, the transport, the endpoint or tool, the role named, the roles held, the time, and the ids of the principal's most recent audited statements. Their text stays in the query audit log and is read under the `view_governance` right.

The org's administrators are emailed where the deployment sends mail. The event is also posted as JSON to the operator's security webhook when `security.webhook_url` is set. What leaves the org names the principal, credential id, transport, endpoint, role named, time and severity, with a link to the admin view; it carries no statement and no held role. A notice that cannot be delivered is logged and never undoes the refusal or the suspension.

### Naming the org

Under multitenancy every request names the org it is for. Belonging to exactly one org does not name it: a request that names none is refused, and the refusal says what to send. Each surface names an org this way:

| Surface | How a client names the org |
| ------- | -------------------------- |
| HTTP (UI, REST, GraphQL) | The org's own hostname, `acme.provisa.dev`, or the `X-Org-Provisa` header on the control-plane host |
| pgwire | The database name (`psql -d acme`, a BI tool's database field), or the org's own hostname dialed over TLS |
| Bolt | The database name, `<org>.provisa_<role>` (or `<org>.provisa_ops_<role>`), or the org's own hostname dialed over TLS |
| Arrow Flight | `"org"` in the ticket |
| gRPC | The `x-provisa-org` metadata header |
| MCP (HTTP transport) | The org's own hostname, or the `X-Org-Provisa` header |
| Python client | `org=` on `ProvisaClient`, `connect()` and `adbc_connect()`; `?org=` in a SQLAlchemy URL |

A pgwire client that dials a hostname over TLS sends it in the TLS ClientHello, and Provisa reads the org from there. When the hostname and the database name both name an org and the two differ, the connection is refused; neither is preferred. The database name `provisa`, the default, names no org, and a BI tool connected to an org shows
that org as its database. On Bolt, `SHOW DATABASES` lists one `<org>.provisa_<role>` per org the
user belongs to; a bare `provisa_<role>` is refused under multitenancy, and a session stays in the
org it first named.

A name is a request, not a grant. It reaches the same resolver everywhere, which refuses an org the authenticated principal is neither a member of nor holds the cross-org right for.

A personal access token is issued for one org and names it itself. It opens that org only: a request naming a different org is refused, even when the token's owner belongs to both.

A single-tenant deployment has no org to name. No surface reads a hostname, a database name or a header for one there.

## Secrets across organizations

An organization's secrets are read only by that organization. In Provisa's own store each secret is held under its organization. In a central service (Vault, AWS Secrets Manager, GCP Secret Manager, Azure Key Vault) on a deployment of many organizations, every read is made inside the reading organization's prefix, and a reference that would leave it is refused. The prefixes and the steps to move existing secrets under them are in [Secrets](secrets.md#one-organizations-secrets-in-a-central-service).

## Telemetry across organizations

On a deployment shared by many organizations, the ops signals (`"ops"."traces"`, and on the Trino engine the metrics and logs beside it) are one store every organization's work lands in. Each span, metric point and log record records the organization it was written for, kept as `tenant_id`, and every read of the signals answers only the reading organization's rows, whatever the role. A record made outside any organization's work (the server's start, for one) belongs to none and is read by none. The platform administrator holds no data access in any organization and reads none of them through Provisa.

The ops signals are kept indefinitely on both engines, as the audit log is: compaction rewrites the files they are stored in and removes none of their rows. On Trino they are the `otel` catalog's Iceberg tables. On a native engine (DuckDB) the server lands its own trace records as Parquet files in its telemetry folder and the engine reads them under the same name, `"ops"."traces"`, with the refresh lineage view `"ops"."mv_refresh_lineage"` over them; both are read under the same per-organization rule.

The signals are kept in the clear in their store. A workload that needs more than a per-organization boundary inside one deployment runs on a dedicated deployment; a highly sensitive or regulated one is self-hosted.

## Background work across organizations

A process that serves many organizations runs each one's background work as that organization. Each organization's change processing (the event loop that lands source changes and refreshes the views over them), its replica builds and the table triggers they fire belong to its own runtime: a change is processed by its own organization's job, reads its source with that organization's address and credential, and writes that organization's store. Each environment of an organization holds its own PostgreSQL logical replication slot and publication, named for the organization, the environment and the source, so two organizations that name a source alike on one database each read their own changes.

## Data residency

On a deployment with regions, a table can name one region as its home, and its personal data is stored and processed there.

- Only the home region builds and refreshes the table's replica. Every other region reads that replica in place, with the reader's row and column rules applied in the home region, so only what the reader may see leaves it.
- A home region whose replica is not built, or whose stores cannot be reached, refuses the read (`query.home_region_unavailable`). The source is never read live from another region instead.
- A draft is previewed only where it lives. A draft table that names a region is read for its steward's preview only on that region's nodes and refused elsewhere; the copy the preview lands is kept there for its release. A copy any region holds of a table, draft or published, whose home is now another region is retired and then dropped.
- Setting, changing or removing a table's region needs the `data_residency` right for the regions involved, on top of owning the table through its domain. A move can pass through draft, so the table is served nowhere in between.

Row and column rules written on the answering node's region (`current_setting('provisa.region')`) and on members' `region` attribute decide what crosses between regions. [Regions](regions.md) describes regions, homing and these rules in full.

## Deployment Hardening

### Store credentials and where the stores listen

The bundled stores have no default credentials. The PostgreSQL model store, Redis, MinIO, Grafana's admin account and the Trino cluster's shared secret each take a value generated for the deployment:

- The launchers (`provisa start`, the desktop and server installers) generate them once and keep them in `~/.provisa/store-credentials.env` (mode 600). A value already in the environment is used as given, and a secondary node, which uses the primary's stores, refuses to start without the primary's.
- The Terraform modules generate them with `random_password` and give the same values to every node. They are held in the Terraform state, so protect the state as you would the passwords.
- The Helm chart sets none. It requires a Secret you create, named by `credentials.existingSecret`, holding `pg-password`, `source-pg-password` (the password of `provisa_source`, the login the chart's PostgreSQL sources sign in as), `redis-password`, `minio-access-key`, `minio-secret-key`, `grafana-admin-password` and `trino-shared-secret`.

Redis requires its password, and the PostgreSQL role's password is set again at each start so a volume made earlier follows the deployment's current one. The stores, the federation engine and the telemetry services publish their ports on one address, `PROVISA_STORE_BIND_IP`: `127.0.0.1` on a node of its own, or the primary's private address when secondaries connect to it. Grafana's admin account takes the generated password; the compose stack lets anonymous visitors view dashboards, and the Helm chart admits no anonymous visitor.

### Transport encryption

Every listener Provisa terminates serves TLS (see [TLS versions](#tls-versions)). A server node uses the certificate in `PROVISA_TLS_CERT`/`PROVISA_TLS_KEY`, or generates a self-signed one. The Helm chart serves TLS by default (`tls.enabled: true`) from the `kubernetes.io/tls` Secret `tls.secretName` names.

### The embedded PostgreSQL

The desktop and native tiers run PostgreSQL embedded. On macOS and Linux it listens on a unix socket inside its data directory (mode 700), which only the account that owns the directory reaches. Over TCP (Windows, where it listens on 127.0.0.1), every connection must give a password generated for the data directory and kept in it (`provisa.password`, mode 600). It is never started as root.

### The federation engine (Trino)

- **Between nodes.** A coordinator and its workers authenticate each other with the deployment's generated shared secret (`internal-communication.shared-secret`). Encrypting their traffic is an operator option, off by default. While it's off, that traffic stays inside the deployment's private network or cluster. Turn it on where a compliance or zero-trust requirement asks for encryption inside the deployment. Trino documents it as slowing shuffle-heavy queries (distributed joins, aggregations, window functions) by 10% to over 100%. On a compose deployment it is the setting `engine.trino_internal_tls` (Deployment settings → Engine), with the engine network and the coordinator's pinned address beside it, and it applies at the next start. Under the Helm chart it is the value `trino.internalTls`; the chart generates the CA and certificate the nodes use, keeps them across upgrades, and addresses each node by its pod DNS name. The hosted platform's engines are single-node coordinators, with no traffic between nodes, and refuse it.
- **Spooled data.** Fault-tolerant execution encrypts the exchange data it spools with a key generated for each query and discarded when it ends (`fault-tolerant-execution.exchange-encryption-enabled=true`, set explicitly). Legacy spill to disk is not used.
- **Organizations on one engine.** Each organization's catalogs are its own, named for the organization, and each organization's statements run in its own resource group.
- **Catalogs, and the credentials in them, live only in the engine's memory.** Provisa creates every Trino catalog at runtime, and each holds its source's connection properties, passwords included. Every engine Provisa runs keeps them in memory (`catalog.store=memory`): no catalog is written to the engine's disk, and none is mounted from a file. A coordinator that restarts comes back with no catalogs; each Provisa process notices on its next query, and the engine watcher within a minute, and recreates the catalogs it serves. A Kafka source with SASL credentials needs one file: Trino's Kafka connector reads its client settings only from a file, so Provisa writes them, password included, to `kafka-client/<catalog>.properties`. The file is readable by Trino alone. Where Provisa runs as root, as in the container stack, it is Trino's user's (mode 0600 in a 0700 directory). Where Provisa runs as another user beside Trino's container, as a native install does, it is given to Trino's group instead (mode 0640 in a 0750 directory): the group is `PROVISA_ENGINE_FILES_GID`, 1000 by default, Provisa's user must be a member of it, and a write by a user outside it is refused. A code host's client key is written the same way, and its certificates, which are public, are readable by anyone (mode 0644). In the container stack the directory is a memory-backed volume the API and the engine share. On the hosted platform's engines it is the engine's own Kubernetes Secret, held in the node's memory and readable by Trino's group alone (mode 0440). Either way the file never reaches a disk. On the hosted engines a Kafka source must name a schema registry: one whose topics' columns only the model declares is refused when it is saved or applied, since its table descriptions would need a directory the running engine cannot be given. Starting the stack removes the catalog and Kafka client files earlier releases left on disk.

### Sources on a shared deployment

On a deployment that holds many organizations, an organization's sources may reach only public addresses, never the platform's private network, where its model store, cache and object store are. The check applies when a source is saved, by the UI, the admin API or a configuration apply, and again at every connection and every HTTP redirect. A demo sandbox's sources are further held to the address they were checked at. The deployment's own organization, whose sources the operator configures, is not held.

## Encryption at Rest and the Organization's Own Keys

Encryption under an organization's own key is available, and it is off until the organization turns it on. Nothing is encrypted under a key of the organization's unless an organization admin creates one.

**The organization's encryption key** wraps the organization's secrets, its encrypted columns and its audit query text. An organization admin creates it under **Admin → Org Secrets → Org Key**, or with `PUT /admin/org-encryption`. With no body Provisa generates the key, which is never shown, and a `key_b64` body supplies 32 bytes of your own. `GET /admin/org-encryption` reports only its fingerprint. Without an organization key, the organization's data is wrapped with the deployment's key (`encryption.provider` in `provisa.yaml`). A deployment that configures no encryption provider stores encrypted columns and audit query text unencrypted; secrets are never stored in the clear (see [Secrets](secrets.md#provisas-built-in-store)).

**The organization's folder** holds its uploaded and landed files, its engine's spill files and its temporary files. An organization admin turns its encryption on under **Admin → Org Secrets → File folder encryption**, or with `PUT /admin/org-files` (`{"encrypted": true, "key_reference": "${secret:NAME}"}`). `POST /admin/org-files/generate-key` answers a new 256-bit key once, to be stored in the vault. The key stays in the organization's own vault (AWS Secrets Manager, GCP Secret Manager, Azure Key Vault or HashiCorp Vault). Provisa stores only the reference, and gocryptfs keeps the folder's files encrypted on disk under the key. This needs FUSE, so a Linux host or container with `/dev/fuse`; on macOS the setting is refused.

On a self-hosted deployment, which typically runs one organization on its own engines, turning both on encrypts that organization's secrets, files, spill files and temporary files under its keys:

- The DuckDB engine an organization runs spills to the organization's folder.
- Rows a row filter fetches and uploaded code are staged in the organization's folder.
- Trino's fault-tolerant execution encrypts spooled exchange data with a key generated for each query and discarded when it ends (`fault-tolerant-execution.exchange-encryption-enabled=true`). Provisa does not turn on Trino's legacy spill to disk.
- Trino keeps the organization's catalogs, with their credentials, in memory and writes none to disk (`catalog.store=memory`); a Kafka source's SASL client settings are in a file only Trino reads, by its user or its group, in memory in the container stack (see [The federation engine](#the-federation-engine-trino)).
- A PostgreSQL federation engine writes its temporary files where that PostgreSQL server keeps them, under the server's own storage encryption, not the organization's folder.

### Shared and dedicated hosted platforms

The shared hosted platform isolates organizations logically. One deployment serves them all, and each organization's data stays its own through governance, its own schemas, catalogs and resource groups on the engine, its own keys, per-query keys for spooled engine data, and the refusal of its sources at the platform's private addresses. It is recommended for experimentation and small businesses. A dedicated hosted platform is physically separated, with its own machines, network and stores serving one customer. For highly sensitive or regulated workloads, self-host Provisa inside your own boundary, where your own operators hold every key and every host. The hosted platforms do not carry a SOC 2 report. If you require SOC 2, we recommend self-hosting.

### Python in the browser

Explore's Python and Notebook tabs run Python in the visitor's browser. Every read it makes goes to the server as the signed-in user, with their acting role, organization and environment, and is governed exactly as the same statement from any other client.

## High-Security Mode

`security.mode: high` in `provisa.yaml` asserts one guarantee: the Provisa backend never handles plaintext data. Every column that matters is encrypted at the source, and only a client holding the decryption key can read it. That guarantee has consequences a deployment must plan for.

**What the mode does:**

- **Data endpoints require proof of client-side decryption.** Everything under `/data/` returns 403 unless the caller presents the `X-Provisa-KMS-Key` header, the marker of a JDBC or Python client configured to decrypt locally. A browser or a plaintext REST consumer carries no such key and is refused. The gate is a default-deny over the whole tree: a route added tomorrow is gated on the day it ships, and an exemption has to be argued for.
- **Schema-metadata endpoints stay open.** `/data/sdl`, `/data/introspection`, `/data/schema-version`, `/data/domains`, `/data/proto` and `/data/compile` return no row data, and a client has to read the schema (including which fields are `@encrypted`) before it can connect at all.
- **gRPC and Arrow Flight keep serving, under the same proof.** They are the transports encrypting clients actually use; closing them would leave a high-security deployment with no wire protocol. A data call on either must carry the same KMS key as call metadata.
- **pgwire, Bolt and MCP do not start.** None of the three has a per-connection handshake that can carry a decryption context. A pgwire row set and a Cypher result are plaintext on the wire, and an MCP tool call hands its results to a model as text. A configured port for any of them is refused at startup rather than served.
- **The relationship guard cannot be bypassed.** `ignore_relationships` and `relationship_guard: false` are both ignored; see [Relationship governance](#relationship-governance-v002).

**Verifying a deployment is in the mode:** the startup log names it, a `/data/sql` request without a KMS key answers 403 with a message naming high-security mode, and the pgwire, Bolt and MCP ports are not listening.

## ABAC Approval Hook

This optional external policy hook fires before query execution. When configured, Provisa calls out to your policy engine with the user identity, roles, tables, columns, and operation. The response determines whether the query proceeds. A command registered with **Requires approval** is put to the same hook before each call; see [Command calls](#command-calls).

### Scoping

The hook fires only when a query touches a scoped table or source, so every other query runs with no added cost.

| Config | Effect |
| -------- | -------- |
| `auth.approval_hook.scope: all` | Every registered table triggers the hook |
| `sources[].approval_hook: true` | All tables on that source trigger the hook |
| `tables[].approval_hook: true` | That table triggers the hook |

The flag of a table or a source is also set in the admin UI, as **Requires approval**:

- For a table, on the **API** section of its form. It needs `table_registration`.
- For a source, on the **Governance** section of its form. It needs `source_registration`.

The table form says when its source's flag or `scope: all` already covers the table. Both forms say when no hook is configured. A flag set before then is kept, and applies once a hook is configured. The hook itself is set only in the configuration.

A saved flag takes effect at once, as an applied configuration does, and is recorded in the change history. In the admin API it is `approvalHook` on `tables`, `sources`, `updateTable`, `createSource`, `updateSource` and `updateSourceAllowedDomains`; see [Admin GraphQL](admin-graphql.md). A save that leaves it out keeps the stored flag, and null is refused.

A covered table triggers the hook on every protocol, for reads and writes, and when it is read through a view. Rows pushed to `POST /data/ingest/{source}/{table}` are asked for before any is written. A statement that reads no registered table, such as `SELECT 1`, is not asked for.

`CREATE TABLE … AS SELECT` is asked for once, as a `mutation`, before its query runs. `tables` lists the tables the query reads by id, and the new table as `source.schema.table`, for it has no id yet. The new table is covered by its source's flag or by `scope: all`, so the statement is asked for even if its query reads no table. A filter that must hold on the new table refuses the statement; a filter that names a table the query reads holds on that table.

While a hook is set, nothing Provisa keeps is answered without asking, unless you turn on [remembered approvals](#remembered-approvals). A repeat of a prepared statement is asked for again, and so is a request whose answer is in the response cache. In an environment whose mutations are Reversible, a mutation is asked for once, as a `mutation`. The read of the rows it would change is part of it, holds the same added filter, and is not asked for again.

Building a materialized view over a covered table is asked for as a `build`. Your policy must allow `build`. If it denies operations it does not know, those views stop being refreshed and are read through their definitions.

### Protocols

Three transports are supported:

| Type | Use case | Config field |
| ------ | ---------- | ------------- |
| `webhook` | Any HTTP-capable policy service (OPA, custom) | `url` |
| `unix_socket` | OPA or policy sidecar on same machine | `socket_path` + `url` |
| `grpc` | High-throughput co-located policy service | `url` (host:port) |

The gRPC transport uses the `provisa.auth.ApprovalService` contract defined in `provisa/auth/approval.proto`. Implement this service in your policy engine:

```proto
service ApprovalService {
  rpc Evaluate (ApprovalRequest) returns (ApprovalResponse);
}

message ApprovalRequest {
  string user = 1;
  repeated string roles = 2;
  repeated string tables = 3;
  repeated string columns = 4;
  string operation = 5;
  map<string, string> session_vars = 6;
  string command = 7;         // a command call's name; empty for a query
  string arguments_json = 8;  // a command call's arguments as a JSON object
}

message ApprovalResponse {
  bool approved = 1;
  string reason = 2;
  string additional_filter = 3;  // a condition on the rows; empty for none
}
```

The gRPC channel is persistent, with one channel per Provisa instance reused across all calls to that hook endpoint.

#### Keeping the connection open

Each question sent over `webhook` or `unix_socket` carries a new random id in the header `X-Provisa-Question-Id`. Return it in the same header of the answer, and Provisa keeps the connection for later questions instead of opening one each time. For a Flask service, where `is_allowed` is your policy:

```python
@app.post("/evaluate")
def evaluate():
    return {"approved": is_allowed(request.json)}, {"X-Provisa-Question-Id": request.headers["X-Provisa-Question-Id"]}
```

Returning the header is optional:

| The answer's `X-Provisa-Question-Id` | Effect |
| -------- | -------- |
| The id of the question | The answer is used, and the connection is kept |
| Absent | The answer is used, and the connection is closed |
| Any other id, on a kept connection | The answer is not used, the connection is closed, and Provisa asks the question again on a new connection |
| Any other id, on a new connection | The answer is not used, and the `fallback` policy applies |

Return the id on every answer or on none, once and unchanged: an answer that repeats it, or changes its case, does not name the question. An answer without it on a kept connection is not used, and Provisa asks the question again on a new connection. It also asks again when the service closed a kept connection before answering, so your service may see the same question twice.

A kept connection is not used again after 30 seconds without a question, or once it is 60 seconds old. A change of the service's address or certificate is noticed within that time. The certificate authorities Provisa trusts are read once, so restart Provisa after you change them.

### Request / Response

All three transports carry the same payload:

| Field | Type | Description |
| ------- | ------ | ------------- |
| `user` | string | The authenticated user; `anonymous` where no sign-in is configured (pgwire and Bolt give the name the client sent), or a named system reader for the server's own work. Never empty. See [Who is asked as](#who-is-asked-as) |
| `roles` | string[] | The Provisa role the request acts as |
| `tables` | string[] | IDs of the tables the query reads or writes, including tables behind a view and the tables an entity's hub, values, link or edge table takes its values from |
| `columns` | string[] | Registered names of the columns the query reads or writes, including those used only in a filter or a sort |
| `operation` | string | `"query"`, `"mutation"`, `"build"` for the build of a materialized view, or `"command"` for a command call |
| `command` | string | The command's name for a command call; empty for a query |
| `arguments` | object | The arguments a command is called with; empty for a query |

The webhook and Unix socket transports exchange JSON, with `command` and `arguments` as keys. On gRPC the arguments travel as the JSON text `arguments_json`. The response must include `approved` and may include `reason` (string) and `additional_filter` (string). Only the JSON boolean `true` approves. Any other value, such as `"true"` or `1`, is a denial that says so, whatever `fallback` is set to. A body that is not a JSON object is a denial too.

A denied query is refused with 403 and the code `data.approval_denied`. The reason is in the message.

### Who is asked as

Rows are often read after the request that wanted them has ended. `user` is then the person the read is for:

- Each poll of a live query asks as its subscriber. A person your policy denies after they subscribed is sent no more rows. Each poll is also in the query audit log under that person.
- A mutation kept in a Reversible environment asks as the person who sent it.
- Work a request leaves running in the background, such as a discovery run, asks as the person who started it.
- A scheduled trigger asks as `scheduler:<trigger id>`, and the scheduled relationship checks as `scheduler:relationships:kind_checks`.

A read made for no person is asked for under a fixed name, which your policy can allow or deny:

| `user` | What is read |
| -------- | -------- |
| `system:view-refresh` | The rows a materialized view stores, for every reader. This holds even when a person's request started the refresh |
| `system:build-check` | What a check of a build's rows asks Provisa's data-quality service |
| `system:live-output` | Rows a live query sends to a configured Kafka topic |
| `system:profiler` | A Data Profiler source's scheduled run |
| `system:fake-checks` | The scheduled checks of what fake values disclose |
| `system:model-build` | What a model build measures for columns masked with fake values |
| `system:metadata-export` | Data-quality outcomes a scheduled publish sends to a data catalog |
| `system:demo-data` | The profiles and generated rows of a demo |
| `system:startup` | The read a worker makes before it reports ready |

A policy that allows only users it knows must allow these names, or the work stops where the hook covers a table. A sign-in whose user name equals one of these names is judged as that name, so do not issue such a user name.

Provisa never asks with an empty `user`. A read that names neither a person nor a system reader is refused and logged as an error, even if `fallback` is `allow`.

### Added filters

`additional_filter` is one SQL condition on a row, such as `region = 'east'`. Omit it, or send `null`, to add none.

The condition holds on every covered table the statement reads or writes, in every branch, subquery and view, and it limits which rows a write may touch. Each part joined by `AND` is applied separately. To put a part on one table only, qualify its columns with the table's registered name, with or without its domain: `orders.region = 'east'` or `sales.orders.region = 'east'`. An alias the statement gives a table is not a name the filter can use.

A table in a subquery of the filter is always the registered table of that name. A CTE or a temporary table the caller gives the same name is never read in its place. Write the domain, as in `sales.payments`, when two domains have a table of one name.

The request is refused when the filter cannot hold:

- A covered table in the statement lacks a column the filter reads, and the filter does not name its table. With `scope: all` a view is a covered table too.
- The filter names a table the statement does not read.
- A covered table is read through a view answered from its own stored rows: a bitemporal view, a view of a column transform or a code command, or a copy another region keeps. This applies even if the statement also reads the table directly.
- A covered table's values are read from an entity's hub, values, link or edge table, or on a steward's entity pages (vetoed pairs, oversized blocks, alias conflicts, alias suggestions, name explanations).
- The filter is not one condition: a statement, several statements, a value, an aggregate, or a condition with a parameter such as `$1`.
- A subquery in the filter reads a name that no registered table has, or that more than one has.
- A subquery in the filter reads the row outside it. `id IN (SELECT order_id FROM sales.payments)` works; `EXISTS (SELECT 1 FROM sales.payments p WHERE p.order_id = orders.id)` does not.
- The request is a `build`, whose rows are stored for every reader, or a `command`.

### Command calls

A command with `requires_approval` set (the **Requires approval** switch on the command form) goes to the hook before every call, on every surface. It runs only when the hook approves. The request carries `operation: "command"`, the command's name, and its arguments; `tables` and `columns` are empty.

```json
{
  "user": "dana@example.com",
  "roles": ["analyst"],
  "tables": [],
  "columns": [],
  "operation": "command",
  "command": "create_issue",
  "arguments": {"input": {"title": "Crash on save"}}
}
```

Two refusals, both 403:

- `functions.approval_unavailable`: no hook is configured. Unlike a query, a command that needs approval is never let through without one.
- `functions.approval_denied`: the hook did not approve, or it added a filter, which a command cannot hold. The reason is in the message.

### Remembered approvals

You can have Provisa remember the service's answers for a short time, so that the same person's same query is not asked again within that time. It is off by default. Turn it on under **Admin > Security > Approval Hook**, where it starts at 5 seconds.

The time is the setting `auth.approval_hook.remember_s`, in whole seconds. At 0 it is off; it can be set from 1 to 60. It is also on the settings page's Security card. For a deployment that has no saved value, set the environment variable `PROVISA_APPROVAL_HOOK_REMEMBER_S` or put `remember_s` in the hook's block. A saved value wins over the environment variable, which wins over the config file.

```yaml
auth:
  approval_hook:
    type: webhook
    url: "http://opa.internal:8181/v1/data/provisa/allow"
    remember_s: 5       # 0 (the default) asks the service for every query
```

A saved change needs no restart. The server process that saves it uses it from the next query, and the others pick it up within a few seconds.

With it on, your approval service no longer sees every query, and a change you make at the service takes up to `remember_s` seconds to take effect. The page says so beside the setting.

What is remembered, and for what:

- An answer is used again only for a question that matches in everything the service is sent: `user`, `roles`, `tables`, `columns`, `operation` and the session values. A different column or a different person is asked.
- Only queries are remembered. A mutation, a `build` and a command call are asked every time.
- A denial is remembered for the same time as an approval.
- An approval's `additional_filter` is remembered with it and applied each time the approval is used.
- An answer the service did not give is never remembered: the `fallback` answer for a service that is down, too slow, or behind an open circuit breaker is used for that request only.
- Answers are held in each Provisa process's memory. A change to the hook's configuration starts with none remembered, and so does a change to `remember_s`.

The query audit log says when a statement was let through, or refused, on a remembered answer: its `enforced` column has `"approval": "remembered"`.

### Timeout and Fallback

```yaml
auth:
  approval_hook:
    type: grpc          # webhook | grpc | unix_socket
    url: "localhost:50051"
    timeout_ms: 500     # default 500
    fallback: deny      # allow | deny — applied on timeout or error
    scope: ""           # "" = use per-table/per-source flags; "all" = every registered table
```

On timeout or transport error, the `fallback` policy applies. The default timeout is 500 ms, so a hook that takes longer to answer has not answered. With `fallback: allow`, such a request then runs as if the hook had approved it, with no added filter, even if the hook would have denied it. Set `timeout_ms` above the slowest answer you expect, or keep `fallback: deny`.

A request also has its own time limit, set for the protocol it came on. If that passes before the hook has answered, the request ends with its timeout: the late answer is not used, and neither is the `fallback` policy.

A circuit breaker keeps a slow hook endpoint from holding up every request. It opens after 5 consecutive failures, and the `fallback` policy answers while it is open. After 30 seconds one call is let through as a trial: if it succeeds the breaker closes, and if it fails the breaker opens for another 30 seconds.

### Configuration Example

```yaml
auth:
  approval_hook:
    type: webhook
    url: "http://opa.internal:8181/v1/data/provisa/allow"
    timeout_ms: 300
    fallback: deny

sources:
  - id: analytics_pg
    approval_hook: true   # all tables on this source require hook approval

tables:
  - id: salary_data
    approval_hook: true   # this table always requires hook approval
```

## Secrets

Credentials use `${env:VAR_NAME}` syntax, resolved at runtime. Passwords are never stored in the config DB.

For the full secrets service (vaults, reference syntax, and providers), see [Secrets](secrets.md).
