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
| `scripts/deploy-cloud.sh release-check <ref>` | Checks a release branch or a full commit sha before it is tagged, and names every reason its deploy would be refused. Read-only. |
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
providers initialised by `terraform init`. The module applied is the released tag's own
`terraform/gcp-saas`, run on that state and those variables. The `.tf` files checked out in the directory are
not applied. Every variable the module declares without a default needs a value there,
in a `*.auto.tfvars` file or as `TF_VAR_<name>`. The 519 release first stopped on `tls_domain`,
`acme_email` and `askamerica_api_key` after its test copies were made; the preflight now names each
missing variable before anything is created.

V1 has no migrations. When the kept control database needs its rows changed for the release, set
`CONTROL_DB_CONVERSION` to a file of SQL: one transaction, `BEGIN` to `COMMIT`, safe to run twice.
The release runs it on the new pair's test copy, and on the real database just before the proxy
closes. Unset, nothing runs. The preflight refuses a file that is missing or empty.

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

One more check runs once the old coordinator is awake, before the new slot is created. The key in
the Secret Manager secret `provisa-encryption-key` must be the key whose fingerprint the active
control plane records. A mismatch stops the release with both fingerprints and creates nothing. A
control plane that records no key yet passes, and the new slot's first stored secret records the key
it was given.

At the same point the release reads which Kubernetes namespace the live coordinator runs its engines
in. It stops, with nothing created, when that is the new slot's namespace or is not the one the
release recorded for the old slot.

A tag whose terraform module has no `engine_namespace` field for a slot is refused in the preflight.

## Before a release is published

`scripts/deploy-cloud.sh release-check <ref>` runs the preflight on a branch or a full commit sha
that has no tag yet. It starts no VM and writes nothing to the deployment. Set the same `TF_VAR_*`
values as for the release itself, since the commit's own terraform module is checked against them.

Three checks differ from the preflight, and the output says so:

- The published GitHub release is not checked, because the cut makes it.
- The demo and Zaychik images are checked by a green `build-dmg.yml` dry run on that exact commit.
  The engine image is not checked, because only the publishing run builds it.
- The key in Secret Manager must be a 32-byte key. Its fingerprint is not compared with the control
  plane's, which needs the coordinator awake. The release makes that comparison before it creates
  anything.

`scripts/release_cut_gate.py` starts the "Release: cut" workflow, and only for a commit that passes:

```bash
python scripts/release_cut_gate.py --version v0.1.0-alpha.522 --sha <commit> \
  --blockers <blocker list> --queue <job queue>
```

It refuses in any of these cases, and names each one:

- The commit is not the tip of the release branch.
- A fix marked for the version in the blocker list is missing from the release branch. The commits
  the branch lacks are listed.
- `release-check` fails, run with the commit's own copy of the script. A commit whose script has no
  `release-check` is refused too.

## The deployment's encryption key

Each slot VM reads the master key from `provisa-encryption-key` at boot. It runs with it as
`PROVISA_ENCRYPTION_KEY`. Why one key for all of them? A new slot starts on a copy of the old
control plane, and its stored secrets open only with the key they were written under. A VM with no
key or the wrong one refuses to start and names both fingerprints.

terraform owns the secret. Its value comes from the variable `encryption_key`, a 32-byte key in
base64, given at apply time as `TF_VAR_encryption_key` or in the deployment's git-ignored
`terraform.tfvars`. Never commit it. A new key would leave every stored secret unreadable, so
terraform refuses to destroy or replace the secret version.

`scripts/deploy-cloud.sh patch` and the other source deploys check the same rule in their
preflight. Each VM whose stack the deploy recreates must hold the recorded key in its
`provisa.env`. A VM from a slot created before the secret holds none, so those deploys refuse it
until a release replaces the slot.

Set the secret once, before the first release that needs it, to the key the control plane already
records. In the commands below, `<slot>` is the active slot, as in
`provisa-saas-coordinator-v0-1-0-alpha-519`. The first pair terraform made, slot `base`, is named
`provisa-saas-coordinator` and `provisa-saas-sandbox`, with no suffix.

1. Read the recorded fingerprint on the active coordinator:

   ```bash
   gcloud compute ssh provisa-saas-coordinator-<slot> --zone us-central1-a --project <project> \
     --command "sudo docker exec \$(sudo docker ps -q --filter label=com.docker.compose.service=control-db) \
       psql -U provisa -d provisa -tAc \"SELECT fingerprint FROM deployment_encryption_key WHERE key_id = 'master'\""
   ```

   An empty answer means no secret has been stored yet, and any new key will do:
   `python3 -c 'import base64, os; print(base64.b64encode(os.urandom(32)).decode())'`.

2. Find the keystore that holds that key. The sandbox VM's tiers keep theirs on the VM's disk.
   This prints each keystore's fingerprint and never the key:

   ```bash
   gcloud compute ssh provisa-saas-sandbox-<slot> --zone us-central1-a --project <project> \
     --command 'sudo sh -c "for f in /root/.provisa/*/encryption/master.key; do printf \"%s \" \$f; base64 -d \$f | sha256sum | cut -c1-16; done"'
   ```

   Use the path whose fingerprint matches step 1. If none matches, look in the coordinator's API
   container the same way (`sudo docker exec compose-provisa-1 ...` on
   `/root/.provisa/encryption/master.key`). Stop if no keystore holds it: the stored secrets are then
   unreadable on any new VM, and the maintainer decides what happens next.

3. Copy that key into your shell without printing it, and apply the secret alone. A release's own
   apply refuses any change outside its slot, so this targeted apply comes first:

   ```bash
   export TF_VAR_encryption_key="$(gcloud compute ssh provisa-saas-sandbox-<slot> --zone us-central1-a \
     --project <project> --command 'sudo cat <path from step 2>')"
   cd terraform/gcp-saas
   terraform apply \
     -target=google_secret_manager_secret.encryption_key \
     -target=google_secret_manager_secret_version.encryption_key \
     -target=google_secret_manager_secret_iam_member.encryption_key_reader
   ```

4. Check that the secret's fingerprint is the recorded one:

   ```bash
   gcloud secrets versions access latest --secret=provisa-encryption-key --project <project> \
     | base64 -d | sha256sum | cut -c1-16
   ```

Keep `TF_VAR_encryption_key` set, or the value in `terraform.tfvars`, for every later apply and
release. The preflight names the variable when it has no value.

## Phases

The release records its phase after each step. A failed or interrupted run, started again with the
same tag, skips every phase it has reached.

| Phase | Reached when | Answer to a failure in the next step |
|---|---|---|
| `created` | Both disks are snapshotted, a test copy is made from each, and terraform has created the tag's coordinator and sandbox VM on the copies. The apply is refused if the plan would change anything outside the new slot. | Run `release <tag>` again, or `release-rollback` then `release-finish` to drop the new pair. |
| `configured` | The new pair's startup scripts have finished. The release's engine images and billing settings are in the stack's environment (the Stripe secret key is held back until the cutover), the stack is recreated, and the private plugin is pushed. A deploy without the plugin, for a node that runs one, is refused before the stack changes. | As above. |
| `verified` | The new coordinator runs its engines in its own slot's namespace, read before any test starts. The site, the API, the engine query, the org base domain, the billing plugin check and every published demo pass on the new pair's private address. | As above. |
| `closed` | The new pair's `provisa.env` has the mail key and the Stripe secret key, for its start on the real disks. The proxy is stopped. The site is down from here to `switched`. | `release-rollback`. |
| `switched` | The disks are on the new coordinator, it answers on its private address, and the proxy points at the new pair. | `release-rollback`, or run `release <tag>` again once the cause is fixed. |
| `live` | The old slot's engines are scaled to zero. The site, the API and every demo pass through the proxy, on the real disks. | As above. |
| `recorded` | `active_slot` names the new slot, and terraform has applied the proxy VM's metadata so its next boot keeps the switch. The proxy VM's startup script has run again from that metadata: the tag's `proxy.py` is read back on it and the restarted proxy answers. | As above. |
| `finished` | The old pair, its boot disks, its private addresses and its engine namespace are deleted and read back gone. | Nothing left to answer. |
| `back-closed` | `release-rollback` has stopped the proxy. The site is down from here to `back-switched`. | `release-rollback` again: it moves whatever disk is not yet back. |
| `back-switched` | The disks are on the old coordinator, it answers on its private address, and the proxy points at the old pair. | `release-rollback` again: the proxy stays as it is. |
| `back-live` | The site and the API pass through the proxy on the old pair. | `release-rollback` again. |
| `rolled-back` | `release-rollback` has ended the release: `active_slot` names the old slot, and terraform has applied the proxy VM's metadata. | `release-finish` deletes the new pair. |

Before each walk of the published demos, the release resets the demo tier on the new sandbox VM: the
demo templates and the regions tier's two orgs are removed, and the tier imports them again from its
image. Visitors' sandboxes stay. The reset runs once on the test copy and once on the real disks.

The walk opens one demo at a time, for up to an hour. `DEMO_WALK_AT_ONCE` opens that many beside one
another, and `DEMO_WALK_DEADLINE_S` changes the limit in seconds.

Until `closed`, users see nothing of the release. The old pair serves as before. The script holds
the old coordinator awake while it works, since the cost guard scales that slot's engines to zero
once the coordinator it watches goes down.

## State and resume

The record is a shell file of `KEY=value` lines at `~/.provisa-agent/deploy-cloud/release/state`,
or at `$DEPLOY_STATE_ROOT/release/state` when you set `DEPLOY_STATE_ROOT`. Scratch files go in
`stage/` beside it.

| Key | Holds |
|---|---|
| `TAG` | The release in flight. |
| `SLOT` | The tag's slot: the tag with dots as dashes, `v0-1-0-alpha-519`. |
| `OLD_SLOT` | The slot it replaces. `base` is the first pair terraform made. |
| `OLD_NAMESPACE` | The Kubernetes namespace of that slot's engines, which `release-finish` deletes. |
| `CTL_COPY`, `OBJ_COPY` | The test copies of the two disks. A rerun reuses them. |
| `HAS_SANDBOX` | `1` when the deployment has a sandbox VM. |
| `PHASE` | The last phase reached. |
| `CUTOVER_AT` | The epoch second of the switch, which starts the rollback window. |
| `TIER_RESET` | The control database the demo tier was last reset on: `copy`, then `live`. |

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
7. writes the new pair and its engine namespace into the proxy's and the cost guard's config and
   starts both.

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

Both `release-rollback` and `release-finish` need a value for every variable the tag's module
requires. With one missing they name it and stop before anything is moved or deleted.

`release-finish` refuses inside the window and names the time it ends. It also refuses unless both
data disks are attached to the coordinator that stays.

`release-rollback` inside the window closes the proxy again and stops the new sandbox VM. It moves
both disks back to the old coordinator, starts the old pair, switches the proxy back and verifies the
site. The disks go back with every write the new coordinator made since the cutover. The outage is
the same few minutes as the cutover. Afterwards `active_slot` names the old slot again, the release
is `rolled-back`, and the new pair stays stopped for a look until `release-finish` deletes it with
its test copies. A rollback records `back-closed`, `back-switched` and `back-live` on the way, so a
rollback that stops at any step is answered by running `release-rollback` again. While one of
these phases is recorded, `release <tag>` and `release-finish` refuse.

Before `closed`, a rollback moves nothing. It only marks the release `rolled-back`, and
`release-finish` then deletes the new pair. After `finished` there is no old pair to go back to; a
bad release is answered by the next release.

## What the two slots share

Each slot has its own VMs and its own disks, which are test copies until the cutover. Redis runs on
the slot's VM, and the nightly dumps go to a folder named after the slot. Its engines run in a Kubernetes namespace of their own,
`provisa-engines-<slot>`, with their own grants and secrets. A slot made before this, such as 524,
has its engines in `provisa-engines`.

The control database a release is tested on is a copy, so it names real people and customers. The
new pair therefore gets neither the mail key nor the Stripe secret key until the cutover.

Both slots use these:

| Shared | Why |
|---|---|
| The proxy and its address | It is the switch. It sends to one slot, never to the one under test. |
| The encryption key | The copy's stored secrets open only with the key they were written under. |
| The `*.provisa.dev` certificate | The test asks for the site by its own name. The VMs only read it. |
| The GKE cluster | One cluster fee. The namespaces separate the engines in it. |
| The VMs' service account | It reads the key and the certificate. Each slot is told only its own namespace. |
| The control database's password | It is stored in the database that is copied. |
| The sign-in project and AskAmerica | The same people sign in after the switch. The release only reads them. |

These are not separated yet, because only the application can hold them back. The servers under test
act on what the copied control database holds:

- They join the same Kafka consumer groups as the live servers and can take their messages.
- They run the copy's schedules and call its webhooks.
- They read and write the sources organizations have connected.

## Cost and limits

The new pair runs beside the old one from `created` to the cutover. Until the release records its
slot, the cost guard stops a new instance that has been up for `other_vm_max_hours`, four hours by
default, as it would any unlisted VM of the project. Creation, configuration and verification
must finish inside that bound.

The test runs on engines of its own, billed while they are up. Each release scales the engines of
the slot that stopped serving to zero.

The snapshots and test copies bill only while they exist. The cutover deletes them, and so does
`release-finish` after a rollback.
