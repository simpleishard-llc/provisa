# Setup effort: from an empty machine to the same GraphQL API (2026-12-11)

What a new user writes, types and clicks to get Provisa, Hasura v2 Community Edition, PostGraphile v5 and Apollo Server + Prisma serving the same API over the bench PostgreSQL database with the NYC TLC trips loaded. Requirement REQ-2396, claim 4 (Provisa is easier to set up). Internal analysis.

## The API every product serves

- A trip by id (point lookup).
- A zone's first 10 trips by trip id (filtered list).
- A zone with its first 10 trips, through the zone-to-trips relationship (nested one-to-many).
- The count and total fare of a zone's trips (aggregate).
- The restricted role `card_analyst`, which reads card-paid trips only (`payment_type = 1`). Its filtered list must come back with card-paid trips only, which for the probe zone differ from the unrestricted page.

Each answer is compared with the rows PostgreSQL gives for the same SQL. A product has reached the API when all five come back correct.

## What a new user writes, types and clicks

From `setup_effort.py count`, which reads the committed manifests and files:

| Product | Steps | Commands (install) | Files written | Hand-written lines | Lines edited in generated files | Console actions |
|---|---|---|---|---|---|---|
| Provisa | 3 | 2 (1) | provisa.yaml (67) | 67 | 0 | 0 |
| Hasura v2 CE | 26 | 2 (1) | none | 0 | 0 | 24 |
| PostGraphile v5 | 7 | 4 (2) | graphile.config.mjs (16), postgraphile.tags.json5 (10), restricted.sql (4) | 30 | 0 | 0 |
| Apollo Server + Prisma | 11 | 8 (4) | server.ts (90) | 93 | 3 | 0 |
| Provisa (admin UI) | 57 | 2 (1) | none | 0 | 0 | 55 |

A line is one that is neither blank nor only a comment. Apollo Server + Prisma is the hand-written-resolver baseline and is read apart from the three products that generate their API.

Provisa has two paths to the same API: the config file (the Provisa row) and its admin UI (the Provisa (admin UI) row). The console actions of the two console paths, by kind and by the pages they are taken on:

| Product | Console actions | Clicks | Typed fields | Picks from a list | Pages |
|---|---|---|---|---|---|
| Hasura v2 CE | 24 | 16 | 3 | 5 | not counted |
| Provisa (admin UI) | 55 | 31 | 13 | 11 | 5 |

A click includes opening the UI and a browser reload. A pick is one choice from a list, opening the list included. Hasura's pages were not recorded.

## Where a competitor is simpler

PostGraphile needs fewer hand-written lines: 30 against Provisa's 67. It reads every column's name and type from the database, while Provisa's config lists each of the 24 columns with its type and the roles that may read it. Those column lines are 24 of Provisa's 67. The type cannot be left out, because the server refuses an untyped column at startup.

Hasura needs no written line at all. Its path is two commands and 24 console actions, so a reader who counts a click as cheaper than a line of YAML will find Hasura simpler.

Aggregates are on by default in Hasura. Provisa needs `enable_aggregates: true` on the table, and PostGraphile needs the `@graphile/pg-aggregates` plugin installed and added to its preset.

## Where Provisa is simpler

Provisa has the fewest steps (3) and ties Hasura for the fewest commands (2). Everything lives in one file. PostGraphile needs a config module, a smart-tags file and SQL run against the database; Apollo needs a server program and two edits to files its tools generate.

The role and its row rule take nine lines beside the rest of the config. PostGraphile spends four lines of SQL on it: a database role, its grant on the tables, row-level security turned on and a policy. Whoever runs that SQL needs the privileges to change the tables. A six-line context function in its config then reads the role from a request header. Hasura spends nine console actions on it. Apollo's filter is written into each resolver that reads trips, four places in `server.ts`.

Provisa also needs no console, and leaves no generated file to keep.

## Provisa's admin UI path

The admin UI takes 55 console actions to the API that Hasura's console reaches in 24, on five pages: Sources, Admin, Security, Tables and Relationships. Every action is recorded by `provisa-ui/e2e/bench-setup-ui.spec.ts`, which drives the UI of a fresh install against the bench database, fails if the path differs from `setup-effort/provisa-ui/steps.yaml` by one step, and then asks the five forms of the API it configured. All five came back correct.

Each step below takes more actions than it should:

1. The domain cannot be created where the tables are registered. It takes six actions through the user menu, Admin and Domains (steps 2 to 7).
2. The Register step does not offer a domain created in the same session ([#400](https://github.com/simpleishard-llc/provisa/issues/400)). The user reloads and opens the step again: two actions.
3. The Tables list hides the tables of a domain that got its first table in the same session, because the Domains menu does not learn of it ([#402](https://github.com/simpleishard-llc/provisa/issues/402)). One reload, and a filter typed to find the row among the demo tables.
4. Aggregates cannot be turned on at registration. They take eight actions in the table's editor: Tables, reload, filter, the row, Edit, the API tab, the checkbox and Save.
5. "+ Role" opens a menu (Role, or Derived from attribute) before the form: one click.
6. The role form has no capabilities field. The role is saved, `usage` is picked in its detail, and it is saved again: one extra Save. Without `usage` the role has no schema at all.
7. A table's columns are registered visible to the roles that exist at registration, so the role has to be created before the source. A role added later reads no column until each column's visibility is edited. Nothing in the UI says so.
8. The relationship is not discovered, because the TLC tables declare no foreign key and `pickup_zone_id` does not match `location_id` by name. Its form takes eight actions, one of them changing the cardinality from its many-to-one default.
9. After a source's save the address sometimes keeps `?new=postgresql` ([#401](https://github.com/simpleishard-llc/provisa/issues/401)). A reload then opens an empty New source form instead of the saved source, which costs the user more actions than are counted here: the spec loads the saved source's address.

Two counted actions belong to the bench and not to the UI: the port is typed only because the bench database is not on 5432, and the role's description is required by the form as it is by the config file.

A fresh install serves its domains' root fields with the domain's prefix (`naming.domain_prefix` in the install config), so the UI path's API answers `t__taxiTrips` where the config-file path's answers `taxiTrips`. The forms are otherwise the same queries.

## Wall-clock time and generated files

The integration test carries out every manifest end to end and records, per product, the install time, the time from the first step after the install to the first correct answers, and the lines of each file the tools generated. Its run on the pushed commit is CI run 48790356485 (`tests/integration/test_bench_setup_effort_e2e.py`). The figures are recorded on each test case (`setup_effort` property in the lane's junit) and are to be copied here from that run.

## Found on the way

`Column.data_type` is optional in the config model, yet startup refuses an untyped column with "column taxi_zones.location_id has no data_type; resolve the type at registration — an untyped column cannot be persisted". Every column in a hand-written config therefore carries its type. A role and a row rule each require a `description` as well; the loader refuses the config without them.

`docs/quickstart.md` step 3 shows tables nested under the source with `publish: true`, and columns with neither `visible_to` nor `data_type`. The configuration reference and the loader take a top-level `tables:` list whose columns need both. This path follows the configuration reference.

## Method

Each product's path is its documented quick start, written out step by step in `setup-effort/<product>/steps.yaml`.

Provisa installs with `pip install 'provisa[embedded]'` (with PyTorch's CPU index on Linux), takes one config file and starts on it with `provisa run` (docs/cli.md, docs/configuration.md). Hasura v2.51.9 runs its Docker image against the existing database; the rest happens in the console: Track All, a manual array relationship and a select permission with a row check. Those console actions are counted from the v2 console, and the harness replays each one that saves something as the metadata API call the console makes.

PostGraphile 5.2.2 is two `npm` commands, `graphile.config.mjs` on the Amber preset, a smart tag for the relationship (the TLC tables carry no foreign key) and row-level security for the role, with the role read from a request header. Apollo Server 5.5.4 with Prisma 7.10.1 follows Apollo's "Get started" and Prisma's guide for an existing PostgreSQL project: `prisma init`, the database URL in `.env`, `prisma db pull`, the relation added to the introspected schema by hand, `prisma generate`, and a TypeScript server run with tsx.

A step is one command, one written file, one edit to a generated file or one console action. Edits count too. Hand-written lines are the lines of the files the user writes, plus each line added to or changed in a generated file. Files the tools generate (package files, the introspected Prisma schema, the generated client, Hasura's metadata) are counted separately, from the run.

The prerequisites are on the machine before any clock starts: Docker for Hasura, Node.js 22 for PostGraphile and Apollo, Python 3.12 for Provisa. Each product reads its own database, cloned from the loaded one, so PostGraphile's row-level security reaches no other product. Wall-clock time is machine time; the time a person spends writing or clicking shows up in the line and action counts.

The Provisa server in the timed run is the checkout under test on an isolated control plane, because the release on PyPI trails the commit measured. Its install is timed from PyPI into a fresh virtual environment.

Provisa's admin UI path starts from the same install and `provisa run`. The e2e spec runs it in the browser on an isolated test instance started from the install config, with the bench PostgreSQL in a container of its own; its timing is not part of this report.

Reproduce the tally with `python demo/named/perf/bench/setup-effort/setup_effort.py count`. The timed run is `tests/integration/test_bench_setup_effort_e2e.py`, a targeted CI integration run.
