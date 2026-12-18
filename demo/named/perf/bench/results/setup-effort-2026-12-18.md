# Setup effort, rerun on main (2026-12-18)

The setup-effort comparison of 2026-12-11 (`setup-effort-2026-12-11.md`), counted again after the product changes that followed it (REQ-2400), with Provisa's admin UI now measured on a fresh install. The API, the products and the counting rules are the same as in that report. Requirement REQ-2396, claim 4 (Provisa is easier to set up); the UI target is REQ-2400 as amended 2026-12-18. Internal analysis.

## Headline: the admin UI on a fresh install

On a fresh install the admin UI does not reach the API today. The path stops at the source's Register tables step: with domains off, Register 2 tables refuses both tables with "Choose the domain the tables are registered in." and shows no Domain field to choose one ([#435](https://github.com/simpleishard-llc/provisa/issues/435)). A fresh install runs with domains off (REQ-2400), so every new user who sets up a source from the UI meets this.

The browser test drove the first 21 actions on a fresh-install backend, and the 21st was refused (e2e run 50394939483, `provisa-ui/e2e/bench-setup-ui.spec.ts`). The committed path, `setup-effort/provisa-ui/steps.yaml`, is 38 console actions on 3 pages. Its last 17 actions use the relationship and row-rule forms, whose fields and steps are the ones the 2026-12-11 run passed through on the demo install. Those 17 have not run on a fresh install, so 38 is the manifest's count. It becomes a measurement once #435 is fixed and the test passes.

| Admin UI path | Console actions | Pages | State |
|---|---|---|---|
| 2026-12-11, demo install (domains on) | 47 | 4 | passed end to end |
| 2026-12-18, fresh install (domains off) | 38 | 3 | stops at action 21 (#435) |
| REQ-2400 target, source and its API | 4 | | paste the URI, Done, Review, Skip |

The nine actions a fresh install saves are the domain itself (user menu, Admin, Domains, Add Domain, the id, Save), the reload issue #400 forced, opening Register tables again after it, and the domain pick at registration.

## Against the target: every action beyond the four

The target sets up a source and its API with one paste of the source's URI, then Done, Review and Skip. Today's 38 actions split into the 11 that set up the source and its tables and the 27 that the bench API asks beyond a source's tables.

### The source and its tables (11 actions, the target's 4)

Today's source form takes no pasted URI for a PostgreSQL source. The only connection strings the admin UI splits into fields are a MongoDB connection string in the Host field and a Spark Connect address (`provisa-ui/src/pages/sources/SourceFormFields.tsx`, `components/spark/SparkClusterFields.tsx`). The setup flow's buttons are Save, Register N tables, Reviewed data, Skip step and Finish later; no button is named Done or Review.

| Action | Why it is needed today |
|---|---|
| Open the admin UI | The bench counts it on every console path, Hasura's included. |
| + Source | The Sources page has no URI field; the source form opens from this button. |
| Pick PostgreSQL | The form asks the type first. A URI's scheme names it. |
| Type the source id | The form asks for an id. The target derives it. |
| Type the host, the port, the username, the password, the database (5) | Five fields where the target takes one URI. The port is typed only because the bench database is not on 5432. |
| Save | The target's Done. |
| Register 2 tables | The target's Review: both tables are already selected, as the target requires. Today it registers nothing on a fresh install (#435). |

Today's path has no counterpart to the target's Skip. The test leaves the Review samples and Discover relationships steps undecided and moves on.

### Beyond a source's tables (27 actions)

| Actions | Count | Why |
|---|---|---|
| The restricted role `card_analyst`: Security, + Role, Role, the id, the description, All Domains, Save, the capability `usage`, Save | 9 | The bench API has a role that reads card-paid trips only. Three of the nine are extra even for a role: "+ Role" opens a menu before the form, and the create form has no capabilities field, so the role is saved, `usage` is picked in its detail and it is saved again. The role is created before the source because a table's columns are registered visible to the roles that exist then. |
| Data | 1 | Back from Security to the source form. |
| The relationship: Relationships, + Relationship, the id, source table, source column, target table, target column, cardinality one-to-many, Save | 9 | The TLC tables declare no foreign key, so nothing is discovered. REQ-2400 item 4 creates relationships only from declared keys. The cardinality is changed from its many-to-one default. |
| The row rule: Security, RLS Rules, + RLS, the table, the role, the filter, the description, Save | 8 | The restricted role's row rule, `payment_type = 1`. The description is required, as it is in the config file. |

Aggregates take no action: a registered table serves them by default (REQ-2400).

## Where a competitor is still simpler

Hasura's console path is 24 actions, with no written line. Provisa's admin UI path is 38 by its manifest, and on a fresh install it cannot be finished at all until #435 is fixed. Hasura is simpler.

PostGraphile needs 30 hand-written lines against the 62 of Provisa's config file. It reads every column's name and type from the database, while Provisa's config file lists each of the 24 columns with its type and readers.

## The config file (not the measure that matters, recounted once)

From `setup_effort.py count`, on the committed manifests:

| Product | Steps | Commands (install) | Files written | Hand-written lines | Lines edited in generated files | Console actions |
|---|---|---|---|---|---|---|
| Provisa | 3 | 2 (1) | provisa.yaml (62) | 62 | 0 | 0 |
| Hasura v2 CE | 26 | 2 (1) | none | 0 | 0 | 24 |
| PostGraphile v5 | 7 | 4 (2) | graphile.config.mjs (16), postgraphile.tags.json5 (10), restricted.sql (4) | 30 | 0 | 0 |
| Apollo Server + Prisma | 11 | 8 (4) | server.ts (90) | 93 | 3 | 0 |
| Provisa (admin UI) | 40 | 2 (1) | none | 0 | 0 | 38 |

| Product | Console actions | Clicks | Typed fields | Picks from a list | Pages |
|---|---|---|---|---|---|
| Hasura v2 CE | 24 | 16 | 3 | 5 | not counted |
| Provisa (admin UI) | 38 | 17 | 11 | 10 | 3 |

The competitors' manifests have not changed since 2026-12-11, so their counts stand.

Provisa's config file went from 67 lines to 62. The `auth` section (four lines) is gone: a server with no auth section takes the `X-Provisa-Role` header as given. `enable_aggregates: true` is gone too, since aggregates are on by default. The column types stay. The startup loader assigns no types and refuses an untyped column (`provisa/core/repositories/table.py`). Types are read from the source only on UI registration and import preview. The config path served all five answers correctly against PostgreSQL in CI run 50388093645 (`tests/integration/test_bench_setup_effort_e2e.py`, commit 2ac0b4a53c).

## Found on the way

Issue #435 is the one described above. With domains off, the setup flow's Register tables step refuses every table and offers no way to name a domain.

The committed `provisa.yaml` of 2026-12-11 wrote ten columns as `{name: fare_amount, data_type: numeric(10,2), visible_to: [...]}`. In a YAML flow mapping the comma inside `numeric(10,2)` ends the value, so those columns loaded as type `numeric(10` with an extra key `2)`, which the config model ignored. The file now types them `numeric`. A new unit check matches every key of the file against its model's fields.

## Method

The fresh-install backend is a backend of the e2e lane's own (`provisa-ui/playwright.config.ts`, port 8980), booted from `config/provisa-control-plane-base.yaml`. That file is the install skeleton, `config/provisa-install-base.yaml`, without its sample PostgreSQL source and the table and role that exist only for it, because the lane has no database for that source. It has domains off and `auth: none`, as the setup wizard writes it for an install without sign-in; the wizard's own screens are not counted, as on 2026-12-11. The test routes the UI's API calls to that backend and drives it against the bench PostgreSQL in a container of its own. It records every click, typed field and pick with its page and requires the path to equal the manifest, then asks the five forms of the API. When the test fails, the state the first attempt left is still in the backend, so its retry fails on the role that already exists.

Reproduce the tally with `python demo/named/perf/bench/setup-effort/setup_effort.py count`.
