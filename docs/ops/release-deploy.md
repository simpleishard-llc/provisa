# Deploying a release to cloud.provisa.dev

A release reaches cloud.provisa.dev on new instances. `scripts/deploy-cloud.sh release <tag>`
creates a coordinator and a sandbox VM for the tag and configures them from the release's published
images. Once they pass on their private addresses, the data disks move to them and the site's proxy
switches over. The old pair stays stopped for a rollback window and is then deleted. Nothing is patched
on a live node. `scripts/deploy-cloud.sh patch` stays for hot fixes between releases.

`scripts/deploy-cloud-release.sh` is retired. It installed a release onto the live coordinator, an
instance the release slots replaced, and now refuses every call with a pointer to this page.

Run any of these commands only with the maintainer's go. They change the one cloud deployment.

## Commands

| Command | What it does |
|---|---|
| `scripts/deploy-cloud.sh release <tag>` | Deploys the tag, for example `v0.1.0-alpha.519`, from preflight through the rollback window to the deletion of the old pair. Run again, it goes on from the phase that stopped it. |
| `scripts/deploy-cloud.sh release-rollback` | Ends the release in flight. Inside the window it moves the disks back and switches the proxy back to the old pair. |
| `scripts/deploy-cloud.sh release-finish` | Deletes the inactive pair and reads it back gone: the old pair after the window, or the new pair after a rollback. |

## Before you start

Run the release from a checkout of the tag. Its verify steps are that checkout's own, so a checkout
of another commit tests the new pair against the wrong expectations. You need `gcloud` signed in to
the project and `gh` signed in to GitHub.

The control database must already be on its own disk. That move runs once, apart from any release,
as [Moving the cloud control database to its own disk](control-db-off-node.md) describes. Until it
has run, the preflight refuses the release.

terraform runs in the primary checkout's `terraform/gcp-saas`, or in `CLOUD_TF_DIR` when you set it.
That directory needs the deployment's `terraform.tfstate` and `terraform.tfvars`, with its
providers initialised by `terraform init`. Every variable the module declares without a default needs a value there,
in a `*.auto.tfvars` file or as `TF_VAR_<name>`. The 519 release first stopped on `tls_domain`,
`acme_email` and `askamerica_api_key` after its test copies were made; the preflight now names each
missing variable before anything is created.

The script writes `blue-green.auto.tfvars.json` in that directory. It holds `coordinator_slots` and
`active_slot`, and only the script edits it.

## Preflight

Every check runs before anything is created, and all failures are reported together:

- the tag is a published GitHub release;
- its engine, Zaychik and demo images are on the registry;
- the terraform directory is ready, as above;
- the proxy VM `provisa-saas-front-door` exists;
- no other release is in flight;
- the tag is not the active slot already;
- both data disks, `provisa-saas-control-db` and `provisa-saas-coordinator-data`, exist, are in
  terraform's state, and are attached to the active coordinator.

A refusal ends with `refused before anything was created` and the list of checks that failed.

## Phases

The release records its phase after each step. A failed or interrupted run, started again with the
same tag, skips every phase it has reached.

| Phase | Reached when | Answer to a failure in the next step |
|---|---|---|
| `created` | Both disks are snapshotted, a test copy is made from each, and terraform has created the tag's coordinator and sandbox VM on the copies. The apply is refused if the plan would change anything outside the new slot. | Run `release <tag>` again, or `release-rollback` then `release-finish` to drop the new pair. |
| `configured` | The new pair's startup scripts have finished. The release's engine images and billing keys are in the stack's environment, the stack is recreated, and the private plugin is pushed. A deploy without the plugin, for a node that runs one, is refused before the stack changes. | As above. |
| `verified` | The site, the API, the engine query, the org base domain, the billing plugin check and every published demo pass on the new pair's private address. | As above. |
| `closed` | The proxy is stopped. The site is down from here to `switched`. | `release-rollback`. |
| `switched` | The disks are on the new coordinator, it answers on its private address, and the proxy points at the new pair. | `release-rollback`, or run `release <tag>` again once the cause is fixed. |
| `live` | The site, the API and every demo pass through the proxy, on the real disks. | As above. |
| `recorded` | `active_slot` names the new slot, and terraform has applied the proxy VM's metadata so its next boot keeps the switch. | As above. |
| `finished` | The old pair, its boot disks and its private addresses are deleted and read back gone. | Nothing left to answer. |
| `rolled-back` | `release-rollback` has ended the release. | `release-finish` deletes the new pair. |

Until `closed`, users see nothing of the release. The old pair serves as before. The script holds
the old coordinator awake while it works, since the cost guard scales every engine to zero once the
coordinator it watches goes down.

## State and resume

The record is a shell file of `KEY=value` lines at `~/.provisa-agent/deploy-cloud/release/state`,
or at `$DEPLOY_STATE_ROOT/release/state` when you set `DEPLOY_STATE_ROOT`. Scratch files go in
`stage/` beside it.

| Key | Holds |
|---|---|
| `TAG` | The release in flight. |
| `SLOT` | The tag's slot: the tag with dots as dashes, `v0-1-0-alpha-519`. |
| `OLD_SLOT` | The slot it replaces. `base` is the first pair terraform made. |
| `CTL_COPY`, `OBJ_COPY` | The test copies of the two disks. A rerun reuses them. |
| `HAS_SANDBOX` | `1` when the deployment has a sandbox VM. |
| `PHASE` | The last phase reached. |
| `CUTOVER_AT` | The epoch second of the switch, which starts the rollback window. |

To see where a release stands, read it with `cat`.

A release in flight blocks any other tag, so finish it or roll it back first.

## Downtime during the disk move

A disk attaches to one instance at a time, so the site is down while the two data disks move. The
outage runs from `closed` to `switched`, a few minutes. In that span the script:

1. stops the proxy and the cost guard on `provisa-saas-front-door`;
2. stops the old sandbox VM and the new one;
3. stops the new coordinator, then the old one;
4. detaches each disk from the old coordinator and each test copy from the new one, and attaches the
   disk to the new coordinator under the same device name (`provisa-control-db`,
   `provisa-object-store`);
5. starts the new coordinator, then deletes both test copies and their snapshots and reads them back
   gone;
6. starts the new sandbox VM and checks the API on the new coordinator's private address;
7. writes the new pair into the proxy's and the cost guard's config and starts both.

Why move the object-store disk too? It holds the MinIO warehouse, and the OTel catalog's Iceberg
metastore rows in the control database point into it.

Rows a tester wrote to the test copies are lost with them. The new coordinator starts on the real
disks with every write the old one made up to the stop, which is why the old one is stopped first
and the copies are only ever test data.

## Rollback window

The window is `ROLLBACK_WINDOW_SECONDS` long, two hours (7200 seconds) by default, from the switch.
`release <tag>` waits it out in the foreground, checking the record once a minute, and then runs
`release-finish` itself. If you stop the script during the wait, the release stays at `recorded`;
run `release-finish` once the window has passed.

`release-finish` refuses inside the window and names the time it ends. It also refuses unless both
data disks are attached to the coordinator that stays.

`release-rollback` inside the window closes the proxy again and stops the new sandbox VM. It moves
both disks back to the old coordinator, starts the old pair, switches the proxy back and verifies the
site. The disks go back with every write the new coordinator made since the cutover. The outage is
the same few minutes as the cutover. Afterwards `active_slot` names the old slot again, the release
is `rolled-back`, and the new pair stays stopped for a look until `release-finish` deletes it with
its test copies.

Before `closed`, a rollback moves nothing. It only marks the release `rolled-back`, and
`release-finish` then deletes the new pair. After `finished` there is no old pair to go back to; a
bad release is answered by the next release.

## Cost and limits

The new pair runs beside the old one from `created` to the cutover. Until the release records its
slot, the cost guard stops a new instance that has been up for `other_vm_max_hours`, four hours by
default, as it would any unlisted VM of the project. Creation, configuration and verification
must finish inside that bound.

While the new pair is tested, it shares the engine shard `shared_1` with the old one. Queries from
the test and from users meet on the same engine. This is accepted while nobody runs the cloud
deployment in production.

The snapshots and test copies bill only while they exist. The cutover deletes them, and so does
`release-finish` after a rollback.
