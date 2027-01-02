# The CI, and the rules for changing it

Read this before you touch `.github/` or `scripts/ci/`.

Every construct described here has run on GitHub. The run that proved it is in the table at the
end; what has not run yet is listed there too, as unproven.

## The map

Three kinds of file. A change belongs in exactly one of them.

**Composite actions** (`.github/actions/<name>/action.yml`) — one kind of setup each. A job gets
its setup from the action and never repeats the commands.

| Action | What the job has afterwards | Inputs |
| --- | --- | --- |
| `setup-python` | uv, and the locked environment in `.venv` | `extras`, `client`, `cache`, `sync` (false: uv only) |
| `setup-ui` | Node at `.nvmrc`, `provisa-ui/node_modules`, optionally Chromium | `install`, `graph-render`, `playwright` (`none`, `chromium`) |
| `trino-plugins` | the pinned Trino plugin jars and the `provisa-functions` plugin, each jar's sha256 checked; fetched from Maven once per pin by the priming job, and held in main's cache by `.github/workflows/pgwire-bundle-cache.yml`: a branch saves its own copy only when its pins differ from main's (`test_a_branch_saves_the_trino_plugins_only_when_its_pins_differ_from_mains`); a miss elsewhere answered by the run's artifact, so parallel jobs never fetch (`test_every_plugin_restore_waits_for_a_job_that_primed_the_cache`) | `phase` (`prime`, `restore`, `keep`), `key-prefix`; outputs `cache-hit`, `jars` |
| `zaychik-image` | `restore`: the `zaychik:latest` image the core services start, loaded from the run's artifact; `prime` and `keep`: the image pulled from `ghcr.io/simpleishard-llc/provisa-zaychik` by a tag made of the content of `zaychik/` and the platform, and built and pushed only when that tag is absent (`test_the_zaychik_image_is_built_only_when_its_content_has_no_tag`); a run with no `push-token` builds and does not push; `.github/workflows/zaychik-image.yml` has main's in the registry for both platforms | `phase` (`prime`, `restore`, `keep`), `tag`, `push-token` |
| `duckdb-ext-wheels` | this commit's provisa-duckdb-ext wheels for the runner's Linux platform, in the directory `PROVISA_DUCKDB_EXT_WHEELS` names (an image build's `duckdb-ext-wheels` context); mirrored and built once per change to their sources, a miss elsewhere answered by the run's artifact | `phase` (`prime`, `restore`); output `dir` |
| `pgwire-bundles` | every pgwire connector bundle staged in `~/.cache/provisa/runtime_deps`, each launcher checked; staged from Maven once per pin by the priming job (after `setup-python`), and held in main's cache by `.github/workflows/pgwire-bundle-cache.yml`: a branch saves its own copy only when its pins differ from main's (`test_a_branch_saves_the_pgwire_bundles_only_when_its_pins_differ_from_mains`); a miss elsewhere answered by the run's artifact, so parallel jobs never fetch (`test_parallel_jobs_restore_the_pgwire_bundles_one_job_staged`); a job whose `PROVISA_RUNTIME_DEPS_CACHE` names another directory is refused (`test_a_job_that_reads_its_bundles_elsewhere_is_refused`); an image build mounts the same directory as its `pgwire-bundles` context (`PROVISA_PGWIRE_BUNDLES`), so its stage step fetches none (`test_every_image_build_stages_the_pgwire_bundles_its_job_primed_or_restored`) | `phase` (`prime`, `restore`, `keep`); outputs `cache-hit`, `dir` |
| `rust-toolchain` | the pinned Rust toolchain a code source is compiled with, in `~/.cache/provisa/runtime_deps/code`, for Linux x86_64; fetched from static.rust-lang.org once per pin by the priming job, and held in main's cache by `.github/workflows/pgwire-bundle-cache.yml`: a branch saves its own copy only when the toolchain's pins differ from main's (`test_a_branch_saves_the_rust_toolchain_only_when_its_pins_differ_from_mains`); a miss elsewhere answered by the run's artifact, so the unit shards never fetch (`test_every_job_that_runs_the_unit_suite_restores_the_toolchain_one_job_primed`) | `phase` (`prime`, `restore`, `keep`); output `cache-hit` |
| `maven-jars` | the other Maven Central jars a lane's tests load (`tests/maven_jars.py`), cached under their SHA-256 and checked on every use; held in main's cache by `.github/workflows/pgwire-bundle-cache.yml`: a branch saves its own copy only when its pin script differs from main's (`test_a_branch_saves_the_maven_jars_only_when_its_pin_script_differs_from_mains`) | `phase` (`keep`, `restore`), `script`, `path`; output `cache-hit` |
| `jdbc-driver-maven` | the Maven repository the JDBC driver's `verify` runs from, handed from one job of a run to its core lanes as an artifact; only `main` saves the cache entry, held there by `.github/workflows/pgwire-bundle-cache.yml` (`test_only_main_saves_the_entry_every_branch_restores`) | `phase` (`prime`, `keep`, `restore`) |
| `pyodide-downloads` | every file `provisa_notebook.build` downloads (Pyodide and its packages), from the cache or one download, in the directory `PROVISA_NOTEBOOK_DOWNLOADS` names | `python`; outputs `dir`, `cache-hit` |
| `python-runtime-wheels` | this commit's provisa-python-runtime wheels, built by the release's own builder from the pins (or restored from the cache keyed by them), in a directory added to `PIP_FIND_LINKS`: a lane never asks PyPI for a version a release has not published yet; held in main's cache by `.github/workflows/pgwire-bundle-cache.yml`: a branch saves its own copy only when its pins or its builder differ from main's (`test_a_branch_saves_the_runtime_wheels_only_when_what_they_are_built_from_differs_from_mains`) | `python`; output `dir` |
| `local-pip-index` | the run's own wheels and the third-party wheels they need (laid out by `scripts/ci/stage_local_registries.py pip-index`), each file checked against the index's `SHA256SUMS` and served on 127.0.0.1: an install test's only index, PyPI never asked (`test_the_install_reads_only_the_checked_local_index`) | `dir`; output `url` |
| `mssql-odbc` | ODBC Driver 18, registered | none |
| `docs-site-deps` | MkDocs and its plugins | none |
| `dockerhub-mirror` | the docker daemon pulling Docker Hub images through `mirror.gcr.io`, which needs no account, and checked to have taken it; run before any step that loads, builds or pulls an image, since it restarts the daemon, by `lane.yml` and by every `integration-suite-lanes.yml` job with steps of its own (`test_suite_job_with_its_own_steps_runs_the_mirror_first`) | none |
| `free-runner-disk` | the runner image's unused toolchains (.NET, Android, GHC, CodeQL) removed from `/`, and `df -h /` printed | none |
| `demo-bundle` | a named demo's bundle in `dist/demos/` (its seed, logs and database dump), its data stores down again | `demo`; output `bundle` |
| `release-metadata` | the channel, the PEP 440 version, every asset name (18 outputs) | `version` |
| `ensure-release` | the draft GitHub release for a tag | `tag` |
| `attach-release-assets` | a release asset attached to the draft, by the job that built it | `tag`, `files` |
| `check-release-asset-size` | a failed step when any file is 2 GiB or more, the size GitHub refuses as a release asset; run before a dry run keeps an asset and inside `attach-release-assets` | `files` |
| `apple-signing` | a keychain holding the Developer ID certificate | `p12-base64`, `p12-password` |
| `nixos-vm` | a booted NixOS guest with the checkout on its disk | none |
| `conformance-instance` | a running Provisa instance over the job's PostgreSQL, its model loaded, the job user created and its token in `CONFORMANCE_AUTHORIZATION` | none (reads the job's env) |

**The lane workflow** (`.github/workflows/lane.yml`) — one job with a fixed order of steps. Any
job that runs the container suite or Playwright is a call to it. The order: checkout, the setups
the caller asked for (`odbc`, `python-extras`, `ui`, `java`, `trino-plugins`, `pyodide-downloads`,
`splunk-cim-cache`), the caller's `env`, the sampler, `prepare`, `run`, `after`, `on-failure`
when the lane failed, the cache saves, the uploads. A lane's own logic lives in
`scripts/ci/lanes/`, not in the call.

**The release legs** (`release-*.yml`) — called by `build-dmg.yml`, which holds the triggers
and passes each leg the same `version` and `publish`.

## What starts what

| Trigger | Workflows |
| --- | --- |
| push to `main` | UI Unit Tests, Lint, Requirements CI, CVE Audit, Docker Image, devcontainer-smoke (when the container changed), Deploy Site (when `docs/**`, `site/**` or the like changed), Demo bundles (when a named demo changed), Workers (when `workers/**` changed) |
| pull request | Unit Tests, UI Unit Tests, Lint, Requirements CI, CVE Audit, devcontainer-smoke |
| tag `v*` | nothing: a tag tracks the stage, and Release: cut starts the release workflows on it |
| push to `release/**` | Everything that gates a release: Unit Tests, UI Unit Tests, Lint, Requirements CI, CVE Audit, Docker Image, devcontainer-smoke, Integration suite, UI E2E Core, UI E2E Trino, UI E2E Swap, every Conformance suite |
| every three hours (schedule, from `main`) | Unit Tests. A run with only documentation changed since the newest finished run on `main` cancels itself, so it ends as cancelled and not as a success |
| nightly | Integration suite, CVE Audit |
| 02:00 UTC (schedule, from `main`), ahead of the nightly on `main` | Demo bundles (every published demo whose newest bundle is older than it; a push that changes a named demo builds these too) |
| hourly, and a push to `main` that changes the pins of what it keeps | pgwire bundle, Trino plugin, Maven jar, JDBC driver Maven, Python runtime wheel and Rust toolchain cache (main's) |
| push to `main` that changes `zaychik/` or its action | zaychik image (registry) |
| 17:00 America/New_York (schedule, from `main`) | Release: alpha nightly, which starts the alpha's suites and dry-run build on the new `release/<version>` (a workflow token's push starts nothing) |
| push to `ci/**` touching `.github/` or `scripts/ci/` | CI leaf check |
| push to `ci/**` touching the dev container | devcontainer-smoke |

The warehouse lane, the Salesforce lane and the core UI lane read live credentials. The core UI
lane also resumes a paid Fabric capacity. They run on the triggers above and on a dispatch.
Nowhere else.

## How do I

**Add a test lane.** Add the lane to `LANES` and `SUITE` in `scripts/ci/run_lane.py` (its paths,
its marker, its shard count and bound). The suite's matrix is generated from that table, so the
workflow does not change. For a lane outside the suite, add a job that `uses: ./.github/workflows/lane.yml`
with a `name`, a `run` command, and a `prepare` script under `scripts/ci/lanes/`. A suite lane
whose tests need what no other lane installs (the `vector` lane: the vector extra, with CPU-only
torch) installs it in `scripts/ci/lanes/suite-prepare.sh`, which is given the lane's name, so the
other lanes do not pay for it; keep its marker out of the other lanes' (`_BASE`), and the same
lane in `scripts/test-all`.

**Add a setup step every lane needs.** Put it in the action that owns that kind of setup, or in
a new action. Then give `lane.yml` an input for it. Do not add the commands to a workflow.

**Give one lane a credential.** Declare the secret by name under `workflow_call.secrets` in
`lane.yml`, add it to the `&lane-env` block there, and pass it by name from the one caller that
needs it. The lane's `prepare`, `run` and `after` see it as an environment variable; no other
step does. A secret that is declared but not passed arrives empty, without an error — so a live
lane's first step checks its secrets and fails naming the empty ones.

**Add a source that needs a container.** The test declares the service with a `requires_*`
marker and `tests/conftest.py` starts it; CI has nothing per source. Check which lane's marker
expression in `scripts/ci/run_lane.py` now selects the test, and whether that lane's memory
still holds the new container.

**Finish a release.** After a release is published, the lead runs `python scripts/release_merge.py --version <tag>` from any clone. It merges the release back to `main`, deletes the branch, prints each ref's move, refuses on a conflict and never forces.

**Add a release artifact.** Name it in `release-metadata`, build it in the leg for its platform,
and add it to the one file list in `release-publish.yml` ("Release assets present"). Not yet
proven on GitHub: see the table.

**Prove a change to a leaf.** Commit it on a `ci/**` branch and hand the hash to the lead, who
pushes. The push starts the CI leaf check, which runs each action and the lane workflow alone
and asserts what each leaves behind. Minutes, no secrets.

## Rules

Each rule is held by the test named beside it, in `tests/unit/`. A rule marked *no test* is held
by review alone.

1. A setup step exists once, in an action. A copy drifts, and the drift shows up as one lane
   failing for a reason the others do not have. — `test_no_workflow_step_carries_setup_an_action_owns`,
   `test_each_owned_setup_is_in_exactly_its_own_action`
2. A lane is a call to `lane.yml` plus scripts under `scripts/ci/lanes/`. Inline steps skip the
   uploads and the failure report. — `test_every_job_that_runs_the_container_suite_or_playwright_is_the_lane_workflow`
3. A lane script starts with `set -euo pipefail`, and no step pipes a command that can fail
   into another without `pipefail`. A masked exit status is a red lane reported green. —
   `test_a_lane_script_fails_loud`, `test_no_workflow_step_hides_a_failing_command_behind_a_pipe`
4. Secrets are declared and passed by name. Never `secrets: inherit`, never `toJSON(secrets)`.
   An action reads none; its caller passes values as inputs. —
   `test_no_workflow_inherits_secrets_or_serialises_them`, `test_an_action_reads_no_secret_itself`
5. No step prints its environment, and no secret goes on a command line or into `echo`. —
   `test_no_step_or_lane_script_prints_its_environment` (the command-line half: *no test*)
6. Nothing leaves a run before every build has succeeded. A release published beside a failed
   build has happened once. — `test_no_publication_is_reachable_without_every_build`,
   `test_every_step_of_the_release_that_leaves_the_run_waits_for_publish`
7. A test that did not execute is reported as not executed, by name. It is never counted as
   passed. — `test_a_test_that_did_not_run_is_named_and_counted_as_not_executed`
8. Never put `continue-on-error` on a job whose failure a later job's condition must see: the
   later job sees `success`. — `test_no_proof_job_fails_on_purpose_uncontained_and_no_needed_job_is_contained`
9. No workflow is red by design. People stop reading red. — same test as rule 8
10. Reusable workflows nest four deep at most; GitHub refuses a fifth. —
    `test_reusable_workflows_nest_no_deeper_than_github_allows`
11. A workflow that costs money or reads live credentials runs only on the triggers in the
    table above. — `test_the_salesforce_lane_runs_only_when_a_dispatch_asks_for_it`; the others: *no test*
12. A change to a leaf is proven on a `ci/**` branch before it reaches main. — *no test*
13. Teammates do not push, dispatch or re-run. The lead does, one suite at a time. — *no test*
14. Unit failures are found locally, not in CI. Run the tests for what you changed, the tests
    that import it, and the guards it could trip. — *no test*
15. A failure has a cause. Read the error and find it; do not re-run to make it pass. — *no test*
16. A defect that lets a caller exceed their rights, or that exposes a secret, goes to the lead
    for a private advisory. The public issue follows once the fix is on main. — *no test*
17. What one job of a run hands to another is an artifact of the run, never a cache entry: GitHub
    evicts entries once the repository's 10 GB is full. —
    `test_no_job_depends_on_a_cache_another_job_of_its_run_saved`
18. A run on a tag restores main's caches and saves none: no other ref can read a tag's entry. —
    `test_a_run_on_a_tag_saves_no_cache`

## What has been proven, and where

| Construct | Run |
| --- | --- |
| Every action except `apple-signing` and `nixos-vm`, each alone | 37985386268 |
| `trino-plugins`: miss on a fresh key, save, hit on a fresh runner | 37981549282 |
| `lane.yml` end to end; `matrix.*` in a call's `with:` and `secrets:`; boolean expressions as inputs; a folded `run`; `retention-days: 0`; the `&lane-env` alias | 37981549282 |
| A failed lane still runs `on-failure` and `after`, and uploads | 37981549282 |
| A lane contained with `failure-expected` does not fail its run | 37985386268 |
| A release job runs although a job it needs was skipped | 37981549282 |
| A release job does not run after a failed need | 37981549282 |
| A job failed under `continue-on-error` shows `success` to its dependant | 37983239912 |
| Real callers through `lane.yml`: amd64-only engines, the suite's neo4j lane, the UI Trino lane | 37985386268 |
| A callable workflow given a few of its declared secrets by name; `inputs.lanes` on a push | 37985386268 |
| The whole suite through `lane.yml`: every lane and shard and the cluster job, with the same counts as main's own suite on the same tree | 38022163213 |
| The UI swap lane through `lane.yml`: it ran, failed for a cause outside the workflow, and uploaded its report and logs | 38022163213 |
| The core UI lane as two jobs with 23 secrets by name: credential files written and removed, the sampler, the not-executed list, reports after failure; a run that would pass its bound stops itself and still writes them | 38050265191 |

Unproven: the core UI lane PASSING (run 38050265191 found its cause -- the runner out of memory
with ten databases started at once -- and the specs' fix has not run yet); the release legs (a
dry run); the warehouse and Salesforce jobs with secrets passed by name; `integration-suite.yml`
as main's caller of the lanes (its first suite on main).
