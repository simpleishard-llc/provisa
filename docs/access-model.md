# Access Model

Your rights in Provisa are a composition. **Scope** says where a column reaches. **Capabilities** say which features a role may use. **Read constraints** say which tables, columns and rows those features read, and **write restrictions** say which of them a role may change. Nothing else enters into it. No role bypasses the rules, and no domain is an exception.

Anyone can work out a role's rights from what is written down, whether they hold the role or audit it. Defaults and composition keep this from turning into a stream of manual exceptions.

Scope, capabilities, read constraints and write restrictions are part of the seven dimensions in the model. [Security Model](security.md) maps all seven with the inheritance rules for roles and domains.


## Scope

Every column has a scope. A scope answers two questions about the column: which roles read its data, and which roles see that it exists. There are four scopes.

| Scope | Data: who reads it | Metadata: who sees the column exists |
| --- | --- | --- |
| `own-domain` | Roles granted the table's own domain directly. A role granted `"*"` counts. | The same roles. Everyone else sees no column. |
| `domain` (the default) | Roles that reach the table's domain, through a parent domain if need be. | The same roles. Everyone else sees no column. |
| `listed` | As for `domain`. | Every role in the organisation sees the table's name and the column's name. Nothing else is shown: no description, type, sample, value or count. |
| `public` | Any role the column's restriction names, in any domain. Masks, row rules and limits apply as they do inside the domain. | Every role in the organisation sees the names and descriptions. |

A column whose restriction (`visible_to`) lists no role is read by no role, in any scope.

Read `listed` as `domain` plus public metadata. Read `public` as `listed` with the data opened to every domain.

Scope is decided first. The column's restriction (`visible_to`) then picks readers among the roles the scope allows. A role reads a column only if it passes both the scope and the column restriction; each is checked on its own.

The difference between `own-domain` and `domain` shows up only in a domain hierarchy. A role granted `legal` reaches every domain under `legal`, so a `domain` column in a child domain is open to it. An `own-domain` column is not. Reach inherited from a parent domain does not count, even when the column restriction names the role. Only a role granted the child domain itself, or `"*"`, is served the column. The check runs when roles load, at each schema rebuild, so a change to a role's domain access takes effect at the next rebuild.

Viewer holds no meta grant: `catalog_read` is held by a role that names it. On SQL, a role with no meta grant still sees core metadata for the tables of non-system domains it can read, write or list, on the pgwire catalog and in meta. List means metadata only, and querying a table a role only lists is refused. The gRPC proto, JSON:API, GraphQL, Cypher, SPARQL and OpenAPI show what a role can read or write. Every catalog is scoped to a role's data domains, and shows a system domain only to a role holding it.

Use `listed` to make a table discoverable. Someone in another domain can find its keys and ask its owners for access, and still reads nothing until they are granted a role the column restriction names. A table appears outside its domain only through its listed or public columns.

### Scope is a property of the column

Scope belongs to the resource. It sits on the column and says how far the data reaches, whoever asks. It is separate from roles, which carry capabilities and read constraints.

That separation keeps security rules short. One scope on a column covers every role, those that exist now and those created later. One rule on a domain does the same. You do not revisit the rule when a role is added.

### Not an OAuth scope

The word "scope" here does not mean an OAuth scope. An OAuth scope is attached to a token. It limits what a client may do on a user's behalf, so it sits on the grant side. A Provisa column scope is attached to the column and limits how far the data reaches, so it sits on the resource side.

The two do not interact. Provisa does not read OAuth scopes to decide what a role may read. A personal access token is narrowed by the roles you issue it for. When you sign in to a source such as Microsoft 365, Provisa asks that provider for OAuth scopes. Those belong to the provider and are not touched by a column's scope.

## Domain hierarchy

A domain may sit under one parent domain, such as a business unit with the organizations inside it. Reach flows down and never up.

- **Roles.** A role granted a parent domain reaches every domain under it, at any depth. That includes domains added later, and the role is not edited. Granting a child domain gives nothing upward.
- **Sources.** A source allowed to the parent is allowed to its children.
- **Row filters.** A row filter on a parent domain applies to the tables of every domain under it. It is ANDed with the child's own filter and with every other ancestor's. A child only narrows.
- **Stewards.** A domain with no steward uses its nearest ancestor's.
- **Tables.** A table sits in exactly one domain, whether or not that domain has children, and you address it as `domain.table`. Nothing is namespaced per domain.

### Example: legal and executive_litigation

`executive_litigation` sits under `legal`. Two roles matter here. `legal_viewer` is granted `legal`. `exec_litigation_counsel` is granted `executive_litigation`.

You declare a new table, `executive_settlements`, in `executive_litigation`. Its sensitive columns, such as the settlement amount and the counterparty, get the `own-domain` scope.

- `exec_litigation_counsel` reads them, as its column restrictions allow.
- `legal_viewer` is never served them. It reaches `executive_litigation` only through `legal`, and that does not count.
- A legal role created next year is never served them either. Nobody edits anything for that to hold.

Without `own-domain` you would build the same wall by hand. With the default setting, every column's restriction names Viewer at registration, and `legal_viewer` is built on Viewer, so it is named by default. You would clone the roles that need the data and rewrite each column's restriction to name only the clones. Then you would add a row filter on `executive_litigation` for every legal role, so that those roles read no rows of the tables it holds. The filter fails open. A legal role created later has no filter and reads every row. Each new role is a chance to forget one.

With `own-domain`, one setting on the column replaces all of that.

The domain row filter still has its job. Put a filter on `legal` and it narrows the rows of `executive_litigation` tables that legal roles already read. A column's scope decides whether a role is served the column at all. A row filter decides which rows of the columns it is served.

#### When a sibling fits better

A child domain suits a team whose data legal should mostly reach, with a few exceptions. Reach flows down and row filters carry down, and `own-domain` marks the exceptions.

If the exceptions would be most of the child's columns, make `executive_litigation` a sibling of `legal` instead. Legal roles then reach nothing in it unless you grant them the domain. You grant `public` or `listed` on the few columns you want to share. A sibling costs you the inherited reach and filters. If you find yourself marking nearly every column `own-domain`, that is the sign.

## Capabilities

A capability opens a feature, such as querying, registering sources or managing data quality checks. It never widens what you can read or write. Whatever a feature shows or changes stays inside your read constraints and write restrictions, and that includes names, counts, error text, lineage, profiling results and exports.

Roles carry capabilities. Provisa ships a set of standard roles, and you build your own roles on top of them. Each standard role does one job, so you can give a person exactly the rights you want by assigning the roles for the jobs they do.

| Standard role | Built on | Adds |
| --- | --- | --- |
| Viewer | | Reading the glossary and data products, and switching between the environments you are assigned in |
| Analyst | Viewer | Querying, query development, running commands and reading data quality results |
| Data writer | Analyst | Writing data and reading full results |
| Developer | Analyst | Authoring the model: views and relationships across the whole catalog, and managing the environments you create |
| Modeler | Developer | Joining across relations that no approved relationship covers yet |
| Data product owner | Viewer | Nothing of its own: name it in a data product's Owner field and it edits that product |
| Security admin | Viewer | Row rules, column restrictions, masks and sensitive columns |
| Data steward | Security admin, Analyst | Glossary editing, relationships and full results |
| Data quality steward | Viewer | Managing checks, expectations and promises |
| Source admin | Viewer | Registering sources and tables |
| Member admin | Viewer | Adding and removing members, and assigning their roles and entitlements |
| Org operator | Viewer | Org settings, observability, and approving views and relationships |
| Org admin | Developer, Data writer, Data product owner, Data steward, Data quality steward, Source admin, Member admin, Org operator | Managing any environment and its data choices, overriding any glossary term, and editing every data product |
| Platform admin | | Running the platform. It holds no right to any organization's data |

Developer writes no data. An application, a pipeline or a person who must write data is assigned Data writer. Someone who builds the model and also loads data holds both roles.

Provisa maintains the standard roles, and you cannot edit them. They mean the same thing in every environment. You extend them with child roles of your own. Standard roles are the palette: when Provisa adds a capability to one, a role built on it holds that capability only once it is given it.

### Holding several roles

You may hold several roles in an environment, and by default you act with all of them at once. Your rights are the union of what each role holds. Choosing a single role is an optional narrowing. Pick Analyst, for example, to see the data the way an analyst sees it.

An API client chooses the same way. It names the roles it acts as in the `X-Provisa-Role` header, separated by commas, and each one must be assigned to it.

When a member is added to an environment, the admin assigns their roles and entitlements in one step, choosing several roles at once. To let developers add sources in a lower environment, assign Developer and Source admin there. Do not assign Org admin for that purpose.

### Roles per environment

What you may do in an environment comes only from the roles assigned to you there. No environment adds, removes or overrides a right, and an environment's stage (production, preprod, test or development) changes nothing about what anyone may do.

Production is shaped by who holds which role in it. Suppose a member builds the model in their own environments but must not write data or change the model in production. Assign them Developer in their environments and Analyst in production. A pipeline that writes in production is assigned Data writer in production only.

Rights, column restrictions, row rules and masks are part of the model. To change them in production, [deploy the change and restart](environments.md#changing-a-production-model); on a running server the change arrives [within the propagation interval](environments.md#changing-the-model-of-a-running-server). Assigning a role to a person is done directly in the environment.

### Inheritance

Rights and role lists inherit differently.

| | Child role gets |
|---|---|
| **Rights** (capabilities, domains, regions) | What the child is given, narrowed to what its parent roles hold |
| **Role lists** (column restrictions, and the roles a metric, function or webhook names) | Every list that names a parent role admits the child too, beside the lists that name the child |

A role stores what it is given. What the role holds is that set, narrowed to the union of what its parent roles hold. A parent role's narrowing reaches every child and grandchild below it. A role with no parents holds exactly what it is given. Saving a right no parent holds is refused, whether through the UI, the admin API or a configuration file on load.

The role form lists all rights the parent roles hold, pre-selected, for you to unselect. Rights no parent holds are shown disabled.

`"*"` stands for every data domain. Standard roles reach all domains. A Finance steward, built on Data steward, lists the `finance` domain and reaches `finance`. To give a child role reach to a domain, you must hold that domain yourself.

A child role reads only the rows its parent roles could read. The child's row predicate is the child's own rule AND the OR of each parent's rules. A parent role with no row rule allows every row, so one permissive parent removes that restriction for the child role. When a child role has no row rule of its own, the child role reads under its parent roles' rules. A property (rate limit, session variables) comes from the role itself first. When the role sets none, the first ancestor that declares one supplies it. Parents are searched depth-first, in the order the parents are declared.

A role with no capabilities can do nothing with data. It may carry a name or session values for row rules, be named by a command, or serve as a building block that only role lists name.

<a id="grants"></a>

## Read constraints and grants

Read constraints belong to the role and set its ceiling. A role's read constraints are its domains, the column restrictions that name it, its masks and its row rules. The domain constraint is written on the role. A column restriction is written on the column, and the role's page shows the two together. An entitlement is per person and selects only within that ceiling. To grant is to give a person a role or an entitlement.

A column restriction (`visible_to`) is an allow-list of the roles that read the column. When you register a table, every column's restriction names the role you registered as and your organization's default read roles. The default read roles are an organization setting, set on **Admin → Domains → Settings**. Viewer is the default. A new setting applies to columns registered after it is saved; it never rewrites a column already registered.

The column's **Restricted to** cell shows nothing while the list equals the default read roles. Once the list differs from them, the cell shows its roles, and you can change it there. Registration never gives write. Write lists start empty. A write restriction gives one role one operation on a table, and you always make it explicitly.

A column restriction that lists no role means no role can read the column, and its cell says **No role**. This holds in every domain.

To make a column sensitive, remove the default read roles from its restriction and keep the roles that should read it.

You can restrict, mask or configure access only on columns you can read yourself. Rights flow by delegation. The registrant sets the first restrictions, and whoever reads a column can then name further roles in it. This applies everywhere restrictions and masks are written, including the admin API and MCP tools.

Every column keeps a reader. You cannot remove your own read on a column; to keep its values from yourself, add a mask rule for your own role. The column's name stays visible, so you can still administer it. The last role holding read on a column cannot lose it either.

If no role can read a column, register the table again from its source. Registration shows the source's raw schema and sets new column restrictions.

Seeds and demo configurations state their column restrictions explicitly, as every column does.

## No deny

Capabilities, column restrictions and write restrictions only add. Nothing subtracts from what another role or an ancestor holds, so there is no precedence rule to learn. Revoking takes back a grant and nothing more.

Each use of a deny has an additive form.

| You want | Do this |
| --- | --- |
| A role without one capability its parent holds | Leave that capability unselected on the role. |
| A column for everyone except some people | Name the roles that should read it in its restriction, in place of the default read roles. |
| A column whose name is visible but whose values are hidden | Add a mask. Unmasking is a grant. |
| Only some of a table's rows | Add a row rule. A role reads no row its parents could not. |

## What sits outside the rules

Two things stand outside the rules, and neither is a person. Registration is where data enters governance. While you register a source you see its raw schema, and once registration ends your read constraints apply like anyone else's. Provisa's service identity runs background work such as replica builds. It is not capped, and it never shows anything to a person.

## Seeing a role's effective rights

On the Security page, every role's detail panel shows the composition. Its **Details** tab has a **Reach** section, which lists the role's domains and then each column whose restriction names the role or a role it inherits from. **Capabilities** draws the role's lineage from the standard roles down to it, with each node listing what it adds. **Data access** lists every table the role reaches once scope is applied. Each table expands to its columns, showing scope, read or write, mask, row rule and the role the column's restriction names. A derived role carries no capabilities, so its panel has the Data access tab only.

A table's panel answers the same question from the other side. Choose a column and it lists every role that reads it, writes it, sees it masked or has a row rule on it. Each role comes with the chain behind its access: the role the column restriction names, any ancestor it inherits through, the column's scope and the role's reach. Only columns you can read can be chosen.

Both views are capped by your own read rights. They list only tables and columns you can read.

## Personal access tokens

A personal access token acts only as the roles it is issued for, and only while its owner still holds them. It stops working when any of these happens:

- It expires, or its owner revokes it. A revoked token is refused within 5 seconds.
- Its owner loses the roles it acts as in Provisa. Removing the owner's membership in the org revokes all of their tokens for that org.
- For an owner who signs in through OIDC, OAuth, Keycloak or SAML, the owner's last sign-in ends, if the provider supplies the owner's roles (`assignments_source: claims`), or that sign-in carried entitlement lists (an empty list counts), or it carried no issue time (`iat`). The token is refused until the owner signs in again.

Until Provisa has recorded a sign-in, such an owner's token is refused, so the owner signs in once first. LDAP and Firebase accounts are read again at each use; [Security Model](security.md#personal-access-tokens) has the details.

**Closing an account at the provider** does not stop a token by itself when Provisa holds the roles (`assignments_source: provisa`) and the owner's sign-in carried no entitlement lists. Provisa can't ask an OIDC, OAuth, Keycloak or SAML provider about the account. The token keeps working until it expires. So when someone leaves, revoke their tokens yourself, by removing their membership in the org.

## Limits

A role can also carry limits. A rate limit caps how many requests per second the role may send. A row limit caps the rows any result returns, applied as a LIMIT on the statement. Session variables are named values that a statement reads with `current_setting('provisa.<name>')` when the request binds none of that name. Each is the role's own value, or else the first ancestor's that sets it, and each applies on every transport.


## Three layers of administration

The boundary between the platform and an organization is enforced: the platform admin holds no data capability. It decides which organizations exist and who their org admins are, and otherwise never acts inside an organization's data, members, or model. Below that boundary, the layers come from the standard roles' default capabilities. Provisa enforces the capabilities and pays no attention to a role's name, so an organization may group them differently. A small org's admin may hold all of them. A larger org may define a dedicated role for source and table registration, or separate out load management. The layers below describe what the standard roles do.

**Platform admin** sets up the physical infrastructure. The work covers the regions the deployment runs in, the nodes in those regions, each organization's stores and engines within its granted regions, and mail providers.

**Org admin** defines how the organization's data is processed on that infrastructure.

*Sources and placement.* The org admin connects sources and sets each source's or table's home region.

*Load management.* Every source is read either live, replicated, or load-protected, and each is a trade-off between freshness and the load placed on the source.

- **Live read.** Every query hits the source directly. Data is as fresh as the source, and every request adds load.
- **Replicate.** The engine keeps a replica and queries read it, so only refreshes hit the source. Staleness equals the refresh interval, set by `cache_ttl` or a change signal. `replicate: 0` always keeps a replica; `replicate: N` above 0 promotes a table once traffic passes N governed statements per interval (Hot-N). See [The `replicate` setting](configuration.md#the-replicate-setting).
- **Load-protected.** The source is never read live. Queries serve the last snapshot, which the scheduler refreshes when a gate allows it. The gates are `off_peak_window`, a `cache_ttl` cadence and a change signal, and at least one is required. Per-table `load_protected` overrides the source default.
- **Response cache.** With `cache_ttl` set on a source or table, repeat queries within the TTL are answered without touching any source.
- **Concurrency cap.** `max_live_concurrency` on a source caps live reads across all instances at once. Replica reads take no permit.
- **Per-role caps.** `rate_limit` limits requests per second from a role. `max_rows` injects a LIMIT on every result, applied even when the query names none.

See [Freshness and load: who decides](configuration.md#freshness-and-load-who-decides) for the full picture.

*Roles.* The org admin defines each role, with its capabilities and parents, and assigns members to it.

*Outbound syncs.* External catalog connections and metadata exports.

*Registries and AI models.* Package and container registries for the org's code sources; the org's natural-language query vendor and model.

**Data steward** decides how the org admin's data is used, what it means, and who may see it.

- **Use.** Registering tables, naming them, defining relationships, views, and data products.
- **Meaning.** Terms, ontology, descriptions, tags, and classification.
- **Access.** Column restrictions, row rules, masks, fakes for sensitive columns, sensitivity tags, and residency grants on roles.

The steward decides what a role may see. The org admin decides what roles exist and who holds them.

Every admin page belongs to one layer. Its settings are writable only by that layer's capabilities.

## Comparison with other products

Each entry cites that product's own documentation. An empty cell means the cited documentation does not address that question.

| Product | A newly created object | Seeing metadata without data access | Role composition | Who grants access | Deny |
| --- | --- | --- | --- | --- | --- |
| Provisa | The registering role and the organization's default read roles (Viewer unless changed) read every new column. A column restriction that lists no role admits no role. | `listed` scope shows table and column names to every role in the organisation. | Several parents; a role holds what it is given of what they hold. Standard roles are locked and extended by child roles. | Any holder, for columns it can read itself. | None. Restrictions, grants and capabilities only add. |
| Snowflake | "Each securable object is owned by a single role, which by default is the role used to create the object." "Unless allowed by a grant, access is denied." ([access control overview](https://docs.snowflake.com/en/user-guide/security-access-control-overview)) | | Roles are granted to roles, and a role inherits the privileges of roles granted to it. One functional role can receive several access roles ([access control considerations](https://docs.snowflake.com/en/user-guide/security-access-control-considerations)). System-defined roles cannot be dropped ([overview](https://docs.snowflake.com/en/user-guide/security-access-control-overview)). | The object's owner. In a managed access schema, only the schema owner or a role with MANAGE GRANTS ([overview](https://docs.snowflake.com/en/user-guide/security-access-control-overview)). | REVOKE "removes one or more privileges on a securable object from a role or database role" ([REVOKE](https://docs.snowflake.com/en/sql-reference/sql/revoke-privilege)). |
| Databricks Unity Catalog | "The principal that creates an object becomes its initial owner" ([permissions concepts](https://docs.databricks.com/aws/en/data-governance/unity-catalog/access-control/permissions-concepts)). | BROWSE lets users "discover and view metadata about objects without granting access to the underlying data". For tables, views, volumes and functions it is granted at the catalog level only ([privileges](https://docs.databricks.com/aws/en/data-governance/unity-catalog/manage-privileges/privileges)). | Privileges inherit down the object hierarchy, from catalog to schema to table ([permissions concepts](https://docs.databricks.com/aws/en/data-governance/unity-catalog/access-control/permissions-concepts)). | Owners, and holders of MANAGE ([privileges](https://docs.databricks.com/aws/en/data-governance/unity-catalog/manage-privileges/privileges)). | GRANT and REVOKE add and remove privileges. ABAC policies can deny a privilege, and "Denials inherit downward the same way" ([permissions concepts](https://docs.databricks.com/aws/en/data-governance/unity-catalog/access-control/permissions-concepts)). |
| Microsoft Purview | Users see data assets where they hold at least Read permission in Data Map or on the Azure or Fabric resource ([roles and permissions](https://learn.microsoft.com/en-us/purview/data-governance-roles-permissions)). | Global Catalog Reader "can read published artifacts across governance domains that don't have a Local Catalog Reader specified" ([roles and permissions](https://learn.microsoft.com/en-us/purview/data-governance-roles-permissions)). | Built-in roles at the tenant, catalog and governance domain levels. Data Quality Steward and Data Quality Reader are sub-roles that require other roles to be held as well ([roles and permissions](https://learn.microsoft.com/en-us/purview/data-governance-roles-permissions)). | "Only a user with the Governance domain owner role can grant governance domain permissions" ([roles and permissions](https://learn.microsoft.com/en-us/purview/data-governance-roles-permissions)). | |
| Alation | New users get the Viewer role by default. Private data sources need explicit access ([roles overview](https://docs.alation.com/en/latest/welcome/CatalogBasics/RolesOverview.html)). | Viewers are read-only users who search and browse the catalog content they are permitted to see ([roles overview](https://docs.alation.com/en/latest/welcome/CatalogBasics/RolesOverview.html)). | Seven built-in roles, from Server Admin to Viewer ([roles overview](https://docs.alation.com/en/latest/welcome/CatalogBasics/RolesOverview.html)). | Data Source Admins manage a source's settings. Only Server Admin, Catalog Admin and Source Admin users can be assigned as Data Source Admins ([roles overview](https://docs.alation.com/en/latest/welcome/CatalogBasics/RolesOverview.html)). | |
| Collibra | | | Global roles "apply across all Collibra applications and modules". Resource roles "apply to specific data assets or resources". A user can hold roles directly or through group membership ([users, roles and permissions](https://productresources.collibra.com/docs/collibra/latest/Content/Settings/UsersAndGroups/co_user-roles-permissions.htm)). | Resource role membership is managed on each resource ([users, roles and permissions](https://productresources.collibra.com/docs/collibra/latest/Content/Settings/UsersAndGroups/co_user-roles-permissions.htm)). | |
| DataHub | | The Reader role "can read all metadata" ([roles](https://docs.datahub.com/docs/authorization/roles)). | Three built-in roles: Admin, Editor and Reader. Custom roles are not supported. Policies "will only add to what a user can do" ([roles](https://docs.datahub.com/docs/authorization/roles)). | Policies grant further privileges on top of a role ([roles](https://docs.datahub.com/docs/authorization/roles)). | |
| PostgreSQL | "For most kinds of objects, the initial state is that only the owner (or a superuser) can do anything with the object." No privileges go to PUBLIC by default on tables or table columns ([privileges](https://www.postgresql.org/docs/current/ddl-priv.html)). | | A role can be a member of several group roles. Members granted with INHERIT use the privileges of the roles they belong to ([role membership](https://www.postgresql.org/docs/current/role-membership.html)). | The owner. A privilege granted "with grant option" lets the recipient grant it to others ([privileges](https://www.postgresql.org/docs/current/ddl-priv.html)). | Privileges are added with GRANT and removed with REVOKE ([privileges](https://www.postgresql.org/docs/current/ddl-priv.html)). |
| AWS IAM | | | Identity-based and resource-based policies combine as a union ([policy evaluation logic](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_evaluation-logic.html)). | | "An explicit deny in either of these policies overrides the allow" ([policy evaluation logic](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_evaluation-logic.html)). |
| Windows access control lists | | | | | A DACL holds access-allowed and access-denied entries. In the preferred order, explicit deny entries come before explicit allow entries, and explicit entries come before inherited ones ([order of ACEs in a DACL](https://learn.microsoft.com/en-us/windows/win32/secauthz/order-of-aces-in-a-dacl)). |

### Per-role limits

| Product | What a limit attaches to | Request rate | Result size or cost | Session settings |
| --- | --- | --- | --- | --- |
| Provisa | A role, inherited from the first ancestor that sets it | A rate limit per role | A row limit per role, applied as a LIMIT | Session variables per role |
| PostgreSQL | A role | | | `ALTER ROLE ... SET` changes "a role's session default for a configuration variable", and the value takes effect "only at login" ([ALTER ROLE](https://www.postgresql.org/docs/current/sql-alterrole.html)). `CONNECTION LIMIT` "specifies how many concurrent connections the role can make" ([CREATE ROLE](https://www.postgresql.org/docs/current/sql-createrole.html)). |
| Snowflake | A warehouse or the account for resource monitors. The account, a user or a session for statement timeouts | | A resource monitor tracks warehouse credit usage, and "Resource monitors work for warehouses only" ([resource monitors](https://docs.snowflake.com/en/user-guide/resource-monitors)). STATEMENT_TIMEOUT_IN_SECONDS cancels a running statement after a set time, and "can be set for Account » User » Session" as well as on a warehouse ([parameters](https://docs.snowflake.com/en/sql-reference/parameters)). | |
| Hasura | A role, or globally: "API limits can have a global or per role configuration" ([API limits](https://hasura.io/docs/2.0/security/api-limits/)) | Rate limits per minute | Depth, node, time and batch limits | |
| AWS API Gateway | An API key, through a usage plan ([usage plans](https://docs.aws.amazon.com/apigateway/latest/developerguide/api-gateway-api-usage-plans.html)) | A throttling limit and a quota limit per API key. AWS states these "are not hard limits, and are applied on a best-effort basis" ([usage plans](https://docs.aws.amazon.com/apigateway/latest/developerguide/api-gateway-api-usage-plans.html)). | | |

Hasura's API limits are available on Cloud Professional, Cloud Enterprise and Self-Hosted Enterprise ([API limits](https://hasura.io/docs/2.0/security/api-limits/)).
