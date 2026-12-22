# Setup effort: one source and its tables through the URI field (2026-12-22)

A rerun of the admin-UI measure of `setup-effort-2026-12-18.md`, with two changes. The source form now has the URI field (commit c93bba21c5, REQ-2400 as amended 2026-12-18). The measure is narrowed by the maintainer on 2026-12-22: the clicks to create one data source with all its tables and no relationship discovery, that path alone. The restricted role, the row rule and the relationship of the bench API are outside it. Requirement REQ-2396, claim 4; the target is REQ-2400. Internal analysis.

## Headline

The admin UI on a fresh install creates the source and both its tables in 8 console actions on 1 page. Hasura's console takes 6 actions for the same thing. This is a measurement. The browser test drove all 8 actions on a fresh-install backend, the recorded path equalled `setup-effort/provisa-ui/steps.yaml` action for action and page for page, and the tables it registered answered the three forms that need neither the relationship nor the role with PostgreSQL's rows (e2e run 51126218377, provisioning specs lane, commit 94b81769a5, `provisa-ui/e2e/bench-setup-ui.spec.ts`: 1 passed in 4.1 minutes).

## Side by side: the source and its tables

| Provisa admin UI (measured) | Hasura v2 CE console (`hasura/steps.yaml`) |
|---|---|
| Open the admin UI | Open the console |
| Click + Source | Click Data |
| Pick PostgreSQL | Click the default database |
| Click the URI field | Click the public schema |
| Paste the URI | Click Track All under the untracked tables |
| Click Save | Confirm Track All |
| Click Register 2 tables | |
| Click Skip step | |
| **8 actions** | **6 actions** |

The two paths start from different places. Hasura's quick start puts the database URL on the `docker run` command line, so its console opens with the database already connected; its 6 actions only track the tables. Provisa's start command names no database, so its 8 actions include connecting the source.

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

From `setup_effort.py count`. The Provisa (admin UI) row now counts the source and its tables only; the other rows still count the whole bench API, so the console action counts in these tables do not compare like for like. The side-by-side above does.

| Product | Steps | Commands (install) | Files written | Hand-written lines | Lines edited in generated files | Console actions |
|---|---|---|---|---|---|---|
| Provisa | 3 | 2 (1) | provisa.yaml (62) | 62 | 0 | 0 |
| Hasura v2 CE | 26 | 2 (1) | none | 0 | 0 | 24 |
| PostGraphile v5 | 7 | 4 (2) | graphile.config.mjs (16), postgraphile.tags.json5 (10), restricted.sql (4) | 30 | 0 | 0 |
| Apollo Server + Prisma | 11 | 8 (4) | server.ts (90) | 93 | 3 | 0 |
| Provisa (admin UI) | 10 | 2 (1) | none | 0 | 0 | 8 |

| Product | Console actions | Clicks | Typed fields | Picks from a list | Pages |
|---|---|---|---|---|---|
| Hasura v2 CE | 24 | 16 | 3 | 5 | not counted |
| Provisa (admin UI) | 8 | 6 | 1 | 1 | 1 |

## What changed in the harness

A manifest may now name the forms its path is asked (`forms:` in `steps.yaml`); without it every form is asked. The admin-UI manifest names `point_lookup`, `filtered_list` and `aggregate`. The `nested_one_to_many` form needs the relationship and `restricted_role` needs the role, and both are outside this measure. The config-file, Hasura, PostGraphile and Apollo paths are still asked all five.

Reproduce the tally with `python demo/named/perf/bench/setup-effort/setup_effort.py count`.
