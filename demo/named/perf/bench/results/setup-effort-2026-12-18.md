# Setup effort, rerun on main (2026-12-18)

The setup-effort comparison of 2026-12-11 (`setup-effort-2026-12-11.md`), counted again after the product changes that followed it (REQ-2400). The API, the products, the method and the counting rules are the same as in that report. Requirement REQ-2396, claim 4 (Provisa is easier to set up). Internal analysis.

## What a new user writes, types and clicks

From `setup_effort.py count`, on the committed manifests:

| Product | Steps | Commands (install) | Files written | Hand-written lines | Lines edited in generated files | Console actions |
|---|---|---|---|---|---|---|
| Provisa | 3 | 2 (1) | provisa.yaml (62) | 62 | 0 | 0 |
| Hasura v2 CE | 26 | 2 (1) | none | 0 | 0 | 24 |
| PostGraphile v5 | 7 | 4 (2) | graphile.config.mjs (16), postgraphile.tags.json5 (10), restricted.sql (4) | 30 | 0 | 0 |
| Apollo Server + Prisma | 11 | 8 (4) | server.ts (90) | 93 | 3 | 0 |
| Provisa (admin UI) | 49 | 2 (1) | none | 0 | 0 | 47 |

| Product | Console actions | Clicks | Typed fields | Picks from a list | Pages |
|---|---|---|---|---|---|
| Hasura v2 CE | 24 | 16 | 3 | 5 | not counted |
| Provisa (admin UI) | 47 | 24 | 12 | 11 | 4 |

The competitors' manifests have not changed since 2026-12-11, so their counts stand.

## Before and after

| Provisa path | 2026-12-11 | 2026-12-18 | Change |
|---|---|---|---|
| Config file: steps | 3 | 3 | none |
| Config file: hand-written lines | 67 | 62 | -5 |
| Admin UI: console actions | 47 | 47 | none |

The config file lost five lines:

- The `auth` section (four lines). A server with no auth section is unsecured and takes the `X-Provisa-Role` header as given, so the organization administrator and `card_analyst` are both reached without a default assignment.
- `enable_aggregates: true` (one line). A registered table serves aggregates by default (REQ-2400).

Everything else in the file is still required. The 24 column lines stay, each with its type and the roles that read it, and they are now 24 of 62 lines. The domain (two lines) and each table's `domain_id` stay as well. A configuration that states no domain mode keeps domains on, so the tables need a declared domain. Turning domains off takes two lines of `naming`, which saves nothing. The role keeps its description, capabilities and domain list, and the row rule keeps its description. The loader refuses the file without any of them.

## What did not change, and why

**Column types in the config file.** The startup loader still assigns no types. A column the file leaves untyped is refused when the table is stored, naming the column (`provisa/core/repositories/table.py`). Types are read from the source only when a table is registered from the admin UI or through an import preview. `docs/quickstart.md` says the same. So the config path still lists all 24 columns with their types, and the gap to PostGraphile below is unchanged apart from the five lines.

**The admin UI path.** The browser test that counts it, `provisa-ui/e2e/bench-setup-ui.spec.ts`, runs on the e2e backend. That backend boots from `config/provisa-install.yaml`, the demo install, which states `use_domains: true`. A fresh install (`config/provisa-install-base.yaml`) runs with domains off, but no e2e backend boots it. On the demo install the path is the one recorded on 2026-12-11, 47 actions. No change to the source, role, relationship or row-rule forms has landed since 2026-12-12, and issue [#400](https://github.com/simpleishard-llc/provisa/issues/400) (a domain created in the session is not offered at registration until a reload) is still open.

The fresh-install path, with domains off, has not been measured. It should drop the six actions that create the domain, the reload that #400 forces and the domain pick at registration, but that remains unmeasured.

## Where a competitor is still simpler

PostGraphile needs 30 hand-written lines against Provisa's 62. It reads every column's name and type from the database. Provisa's config file lists each of the 24 columns with its type and readers, and without them Provisa would be at 38 lines, still more than PostGraphile.

Hasura's path is two commands and 24 console actions, with no written line. Provisa's admin UI path takes 47 actions on the demo install, nearly twice Hasura's 24. Hasura is simpler on both counts for a reader who counts a click as cheaper than a line of YAML.

Provisa still has the fewest steps (3), ties Hasura for the fewest commands (2), and keeps everything in one file with no console and no generated file to maintain.

## Found on the way

The committed `provisa.yaml` of 2026-12-11 wrote ten columns as `{name: fare_amount, data_type: numeric(10,2), visible_to: [...]}`. In a YAML flow mapping the comma inside `numeric(10,2)` ends the value, so those columns were loaded as type `numeric(10` with an extra key `2)`. The config model ignores the unknown key, so the loader took it without a word. The rewritten file types them `numeric`. The new unit check (`test_provisa_yaml_writes_nothing_the_server_already_assumes`) matches every key of the file against its config model's fields, so a stray key now fails.

## Proof

`tests/integration/test_bench_setup_effort_e2e.py` carried out Provisa's config-file manifest end to end against the bench PostgreSQL in a test stack of its own, and all five answers came back correct: CI run 50388093645 on commit 2ac0b4a53c (1 passed). The admin-UI path's last passing run is the one recorded in the 2026-12-11 report, and its manifest is unchanged.

Reproduce the tally with `python demo/named/perf/bench/setup-effort/setup_effort.py count`.
