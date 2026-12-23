# Setup effort: one source and its tables, from no source, in both consoles (2026-12-22)

A rerun of the admin-UI measure of `setup-effort-2026-12-18.md`, with three changes. The source form now has the URI field (commit c93bba21c5, REQ-2400 as amended 2026-12-18). On 2026-12-22 the maintainer narrowed the measure to the clicks that create one data source with all its tables and no relationship discovery, that path alone. The restricted role, the row rule and the relationship of the bench API are outside it. The same day the maintainer ruled that Hasura start where Provisa starts, with no source. Requirement REQ-2396, claim 4; the target is REQ-2400. Internal analysis.

## Headline

Both paths start with no source and end with both tables answering queries. Provisa's admin UI on a fresh install takes 8 console actions. Hasura v2 CE's console, on an engine started with only its metadata database, takes 12. Both counts are measurements, taken in one run of `provisa-ui/e2e/bench-setup-ui.spec.ts` (e2e run 51181895957, provisioning specs lane, commit 31ba762085: 2 passed in 3.4 minutes). The spec drives each path in full and fails when the recorded path differs from its manifest by one action.

- Provisa's path equalled `setup-effort/provisa-ui/steps.yaml`, as it did in run 51126218377. The two tables answered the three forms that need neither the relationship nor the role with PostgreSQL's rows.
- Hasura's engine ran from `hasura-ui/steps.yaml`'s own start command, and its path equalled that manifest's console steps. The same three forms gave PostgreSQL's rows from Hasura's API.

## Side by side: from no source to both tables

| Provisa (admin UI) | Hasura v2 CE (console) |
|---|---|
| Open the admin UI | Open the console at http://localhost:8080/console |
| Click + Source | Click Data |
| Pick PostgreSQL | Click Connect Existing Database |
| Click the URI field | Click the Database name field |
| Paste the URI | Type the database name default |
| Click Save | Pick Database URL under Connect Database via |
| Click Register 2 tables | Click the Database URL field |
| Click Skip step | Paste the URL |
|  | Click Connect Database |
|  | Click the database default in the sidebar |
|  | Tick every untracked table |
|  | Click Track Selected (2) |
| **8 actions** | **12 actions** |

Each start command names no database. Provisa's is `provisa run`. Hasura's is its `docker run` with only `HASURA_GRAPHQL_METADATA_DATABASE_URL`, the database where it keeps its own metadata (the server's `postgres` database, beside the bench database). The same bench database is then connected in each console by its URL.

The Hasura path is counted by the rules Provisa's is. Clicking into a field and typing into it are two actions, as Provisa's URI field and paste are; Hasura's form asks a database name, empty by default, and a connection method, which defaults to an environment variable, before its URL field shows. PostgreSQL is the default driver on Hasura's Connect page, so no pick is counted there. After Connect Database the console stays on the form, and the source's tables are reached from the sidebar, where its Untracked tab lists both.

The console's getting-started guide and version banner cover the Connect Database button at the lane's 1280x720 viewport. The test sets both aside before the console opens, by the browser-storage keys the console writes when a user closes them, as the Provisa test sets aside its tour offer. Neither close is counted on either side.

## Against the REQ-2400 target of 6

The target lists + Source, the source type, the URI field, paste, Register tables, Skip this step. The measured path has those six and two more:

| Measured action | Target action | Difference |
|---|---|---|
| Open the admin UI | none | The bench counts it on every console path, Hasura's included. |
| Click + Source | + Source | same |
| Pick PostgreSQL | the source type | same |
| Click the URI field | the URI field | same |
| Paste the URI | paste | same. The URI carries the port, because the bench database is not on 5432. The id is proposed from the database name, so none is typed. |
| Click Save | none | The source form is saved before its setup flow shows Register tables. The target's list has no save. |
| Click Register 2 tables | Register tables | same. Both tables are already selected and no domain is asked (domains off). |
| Click Skip step | Skip this step | The Review samples step's Skip step. The flow then rests on Discover relationships, undecided (the test asserts it). |

Without Open the admin UI, which the target does not count, the path is 7 actions against the target's 6. The one action over is Save.

Against the 2026-12-18 run, the source and its tables went from 11 measured actions to 8. The id and the five detail fields (6 typed actions) became the URI field and the paste (2), and the Skip step (1) was added, which the 2026-12-18 run did not take.

## The tally, on the committed manifests

From `setup_effort.py count`. The two console rows, Provisa (admin UI) and Hasura v2 CE (console), count the source and its tables only, and compare like for like. The other rows count the whole bench API. The Hasura v2 CE row is the timed path in `hasura/steps.yaml`, which is the measured console path followed by the relationship and the permission, read from the v2 console and not measured.

| Product | Steps | Commands (install) | Files written | Hand-written lines | Lines edited in generated files | Console actions |
|---|---|---|---|---|---|---|
| Provisa | 3 | 2 (1) | provisa.yaml (62) | 62 | 0 | 0 |
| Hasura v2 CE | 32 | 2 (1) | none | 0 | 0 | 30 |
| PostGraphile v5 | 7 | 4 (2) | graphile.config.mjs (16), postgraphile.tags.json5 (10), restricted.sql (4) | 30 | 0 | 0 |
| Apollo Server + Prisma | 11 | 8 (4) | server.ts (90) | 93 | 3 | 0 |
| Provisa (admin UI) | 10 | 2 (1) | none | 0 | 0 | 8 |
| Hasura v2 CE (console) | 14 | 2 (1) | none | 0 | 0 | 12 |

| Product | Console actions | Clicks | Typed fields | Picks from a list | Pages |
|---|---|---|---|---|---|
| Hasura v2 CE | 30 | 19 | 5 | 6 | not counted |
| Provisa (admin UI) | 8 | 6 | 1 | 1 | 1 |
| Hasura v2 CE (console) | 12 | 9 | 2 | 1 | not counted |

Hasura's pages are not counted. Every address of its console is under `/console`, and the bench has no rule yet for what makes one of its views a page.

## What changed in the harness

Hasura's manifest (`hasura/steps.yaml`) starts the engine with `HASURA_GRAPHQL_METADATA_DATABASE_URL` only. The console's Connect Database save adds the source, and the timed run replays it as the `pg_add_source` call the console makes, filling in the bench database's URL from the run's stack. Its first 12 console steps are the measured ones in `hasura-ui/steps.yaml`, and `test_setup_effort.py` holds the two equal. For the browser test, `setup_effort.py hasura-up` starts the engine from that start command on a docker network the test's database joins; `hasura-down` removes both.

A manifest may name the forms its path is asked (`forms:` in `steps.yaml`); without it every form is asked. Both console manifests name `point_lookup`, `filtered_list` and `aggregate`. The `nested_one_to_many` form needs the relationship and `restricted_role` needs the role, and both are outside this measure. The config-file, Hasura, PostGraphile and Apollo paths are still asked all five.

`count` prints the side-by-side above from the two console manifests.

Reproduce the tally with `python demo/named/perf/bench/setup-effort/setup_effort.py count`.
