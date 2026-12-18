# Moving the cloud control database to its own disk

Requirement: REQ-2421. cloud.provisa.dev keeps its accounts, orgs and models in the control-plane
database, the `control-db` container on the coordinator VM (`compose-control-db-1`,
`pgvector/pgvector:pg16`). Until this move its data is in `/var/lib/provisa-object-store/control-db`,
on the disk that also holds the MinIO warehouse. A blue/green release swaps the coordinator's
instance, so the database gets a persistent disk of its own that can move from one instance to the
next. The database stays a container on the coordinator; only where its files live changes. This
runbook moves the data onto that disk once. Nothing in it runs without the maintainer's go.

## Cost

Prices are us-central1 list prices. Check them against the Compute Engine disk and snapshot pricing
pages before the apply.

| Item | Size | Price | Monthly |
|---|---|---|---|
| `provisa-saas-control-db`, pd-balanced | 10 GB (`control_db_disk_gb`) | $0.10 per GB-month | about $1.00 |
| Snapshot for a release's test copy | the data on the disk, at most 10 GB | $0.05 per GB-month, regional | at most $0.50 a month while it exists; deleted at cutover |
| Test copy made from the snapshot, pd-balanced | 10 GB | $0.10 per GB-month | about $0.0014 an hour while it exists; deleted at cutover |

The disk bills whether the coordinator runs or sleeps. A release holds the snapshot and the test copy
for its test window only, a few hours, which comes to cents. Nothing else is added: no database
server, no machine tier.

pd-balanced gives 3,000 baseline IOPS at any size, which a database's small random reads and writes
need; a 10 GB pd-standard disk gives tens. Grow the disk with `control_db_disk_gb` and `resize2fs` on
the node if it fills. A disk is never shrunk.

## What terraform changes

`terraform/gcp-saas/main.tf` makes these changes:

- creates `google_compute_disk.control_db`, named `provisa-saas-control-db`, in the coordinator's
  zone and protected by `prevent_destroy`;
- attaches it to the coordinator under device name `provisa-control-db`. The google provider
  attaches a disk to a running instance in place;
- adds `control_db_mount` to the coordinator's startup script. It runs
  `terraform/gcp-saas/control-db-mount.sh`, which formats the device only when it holds no
  filesystem and mounts it at `/var/lib/provisa-control-db`;
- changes `control_db_setup` and the control-db compose template so the data is in
  `/var/lib/provisa-control-db/pgdata`.

A startup script runs only at a VM's next full boot (stop and start); a suspend and resume does not
run it. The apply restarts nothing, and control-db keeps running on the object-store disk until the
move switches it.

`control_db_setup` refuses a boot whose data is still in `/var/lib/provisa-object-store/control-db`
while `/var/lib/provisa-control-db/pgdata` holds no database. It exits before it writes anything, so
the compose already installed still names the old directory and `provisa.service` starts on it as
before. control-db never starts empty on the new disk. The serial console shows the refusal.

`scripts/deploy-cloud.sh` refuses the same node: `push_control_db` installs the new compose only on a
node whose `/var/lib/provisa-control-db/pgdata` holds a database, and otherwise says to run the move.

The sandbox VM is unchanged. It reaches control-db at the coordinator's VPC address, as do the
engine pods.

## Steps

All commands run from a checkout of the release being deployed, with `gcloud` signed in to the
project. Run them in one sitting: the apply, the check and the move.

1. Plan and read the plan. Only the disk, the attachment and the coordinator's metadata change may
   appear. The coordinator has to be running when the apply attaches the disk, so start it first if
   it is suspended.

   ```bash
   cd terraform/gcp-saas
   terraform plan -out control-db.plan
   ```

2. Apply it:

   ```bash
   terraform apply control-db.plan
   ```

3. Check. This reads and changes nothing. control-db must answer with its data on the object-store
   disk, the installed compose must name that directory, the disk must be attached to the
   coordinator and its device present, and the disk must hold no database yet.

   ```bash
   scripts/move-control-db.sh check
   ```

4. Move. The site is down from the stop to the start; the dump and restore take most of it.

   ```bash
   scripts/move-control-db.sh move
   ```

   The script checks again and stops `provisa.service` on the coordinator and the sandbox VM. It
   starts control-db alone and waits until no client is connected. It mounts the disk with
   `control-db-mount.sh` and starts a second PostgreSQL, control-db's own image, with its data in
   `/var/lib/provisa-control-db/pgdata`, listening on the coordinator's loopback (port 55432). The
   roles (`pg_dumpall --globals-only`) and every database (`pg_dump -Fc`) are dumped to the
   object-store disk, copied to `gs://<project>-control-db-backups/move/` and restored into the second
   server with owners and grants. Then every table's row count, every schema's objects, the extension
   list and the roles are read on both servers and compared.

   When they match, the second server is removed and the switch follows. The installed control-db
   compose is kept at `/root/.provisa/control-db-moved/docker-compose.control-db.yml`, the compose
   rendered from terraform's template replaces it, and control-db is recreated on the disk. The script
   checks that control-db's data directory is the disk's, starts both stacks, and checks that the
   site and `/health` answer.

   A failure before the switch removes the second server, renames what it wrote to
   `/var/lib/provisa-control-db/pgdata.failed-<time>` and starts the stack again on the object-store
   disk, unchanged. Run `check` and `move` again once the cause is fixed.

5. Verify by hand: sign in with an existing account, open its org, run a query, and walk the demos:

   ```bash
   scripts/deploy-cloud.sh verify-demos
   ```

## Rollback of the move

Before the old data is deleted:

```bash
scripts/move-control-db.sh rollback --discard-writes-since-move
```

This stops both stacks, puts the kept compose back, renames the disk's data to
`/var/lib/provisa-control-db/pgdata.rolled-back-<time>` and starts control-db on the object-store
disk, with the data it held when the move stopped the stack. Accounts, orgs and edits made since the
move are lost, which is what the flag says. Nothing is deleted. The coordinator's next full boot then
refuses as described above until the move is run again, and so does a deploy's `push_control_db`.

## Blue/green: the disk across a release

A blue/green release handles the disk in three steps, each a shell function in
`scripts/cloud-node-lib.sh`. Source the library to run one, as `scripts/deploy-cloud.sh` does.

1. `control_db_test_copy <new-coordinator>` snapshots `provisa-saas-control-db` (a regional
   snapshot), makes a pd-balanced disk from it named `provisa-saas-control-db-test-<time>`, attaches
   that disk to the new coordinator under device name `provisa-control-db` and prints its name.
   Attach it before the new coordinator's first start: its startup script mounts the copy exactly as
   it would mount the real disk. The new coordinator is tested on the rows as of the snapshot, while
   the old one keeps serving. The snapshot is crash-consistent; PostgreSQL recovers it as it would
   after a power loss.
2. `control_db_cutover <old> <new> <copy>` stops the new coordinator and then the old one. It detaches
   the disk from the old one and the copy from the new one, attaches the disk to the new one under the
   same device name, and starts it. Then it deletes the copy and its snapshot and reads both back,
   failing if either remains. The old instance stays, stopped, for the rollback window.
3. `control_db_swap_back <new> <old>` is the rollback within the window: it stops the new coordinator,
   moves the disk back to the old one and starts it. The disk goes back with every write the new
   coordinator made since the cutover, so nothing is lost.

Rows a tester wrote on the test copy never reach the real disk. The copy is deleted at cutover.

## After the move is final

These are follow-up jobs, each its own change:

- delete `/var/lib/provisa-object-store/control-db`, `/root/.provisa/control-db-moved/` and any
  `pgdata.failed-*` directory on the coordinator;
- delete the dumps under `move/` in the backups bucket once the nightly dump has been restored once as
  a test;
- remove the object-store refusal from `control_db_setup` and this script, once no coordinator holds
  data in the old directory.
