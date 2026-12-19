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
- leaves the coordinator's attached disks alone (`ignore_changes`), so `scripts/move-control-db.sh
  disk` attaches the disk under device name `provisa-control-db`;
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
project. Run them in one sitting: the disk, the check and the move.

1. Make and attach the disk. `disk` plans `google_compute_disk.control_db` alone in the primary
   checkout's `terraform/gcp-saas` (`CLOUD_TF_DIR`) and refuses the plan, applying nothing, when it
   would change any other resource; a refusal names each attribute it would change, live value
   first. The script then attaches the disk to the coordinator, waking it first. A disk already made
   and attached is kept as it is. Any failed terraform or gcloud step stops the script.

   ```bash
   scripts/move-control-db.sh disk
   ```

2. Check. This reads and changes nothing. control-db must answer with its data on the object-store
   disk, the installed compose must name that directory, the disk must be attached to the
   coordinator and its device present, and the disk must hold no database yet.

   ```bash
   scripts/move-control-db.sh check
   ```

3. Move. The site is down from the stop to the start; the dump and restore take most of it.

   ```bash
   scripts/move-control-db.sh move
   ```

   The script checks again and stops `provisa.service` on the coordinator and the sandbox VM. It
   starts control-db alone and waits until no client is connected. It mounts the disk with
   `control-db-mount.sh` and starts a second PostgreSQL, control-db's own image, with its data in
   `/var/lib/provisa-control-db/pgdata`, listening on the coordinator's loopback (port 55432). The
   roles (`pg_dumpall --globals-only`) and every database (`pg_dump -Fc`) are dumped to the
   object-store disk, copied to `gs://<project>-control-db-backups/move/` and restored into the second
   server with owners and grants. The second server runs with control-db's `max_connections` and
   `max_locks_per_transaction`, and the disk must have room for every database first. Then every
   table's row count (one statement per table, so no statement holds a lock on every table), every
   schema's objects, the extension list and the roles are read on both servers and compared.

   When they match, the second server is removed and the switch follows. The installed control-db
   compose is kept at `/root/.provisa/control-db-moved/docker-compose.control-db.yml`, the compose
   rendered from terraform's template replaces it, and control-db is recreated on the disk. The script
   checks that control-db's data directory is the disk's and that its lock settings are no lower than
   before, starts both stacks, and checks that the site and `/health` answer.

   A failure before the switch removes the second server, renames what it wrote to
   `/var/lib/provisa-control-db/pgdata.failed-<time>` and starts the stack again on the object-store
   disk, unchanged. Run `check` and `move` again once the cause is fixed.

4. Verify by hand: sign in with an existing account, open its org, run a query, and walk the demos:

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

## Blue/green: the disks across a release

`scripts/deploy-cloud.sh release <tag>` moves two disks to the release's new coordinator: this one
and the object store's (`provisa-saas-coordinator-data`, the MinIO warehouse). The OTel catalog's
Iceberg metastore rows are in the control DB and name objects in that warehouse, so the warehouse
moves with them. Each step is a shell function in `scripts/cloud-node-lib.sh`:

1. `coordinator_test_copies` snapshots both disks (regional snapshots, one timestamp) and makes a
   disk of the same type from each, named `<disk>-test-<time>`. It prints the two names. terraform
   creates the new coordinator with the copies attached under the device names `provisa-control-db`
   and `provisa-object-store` (`var.coordinator_slots`, `terraform/gcp-saas/slots.tf`), so its startup
   script mounts them as it would mount the disks themselves. The new coordinator is tested on the
   rows and the warehouse as of the snapshots while the old one keeps serving. The snapshots are
   crash-consistent; PostgreSQL recovers from one as it would after a power loss.
2. `coordinator_disks_cutover <old> <new> <control-db copy> <object-store copy>` stops the new
   coordinator, then the old one. For each disk it detaches the disk from the old one and the copy
   from the new one, and attaches the disk to the new one under the same device name. It starts the
   new one, then deletes both copies and their snapshots and reads them back, failing if any remains.
   The old instance stays, stopped, for the rollback window.
3. `coordinator_disks_back <new> <old>` is the rollback within the window. It stops the new
   coordinator, moves both disks back to the old one and starts it. The disks go back with every write
   the new coordinator made since the cutover.

Each move first reads which instance its disk is attached to, so a cutover or a rollback that stopped
part way can be run again. A disk attached to any other instance is refused.

Rows a tester wrote on the test copies never reach the real disks. The copies are deleted at cutover.

## After the move is final

These are follow-up jobs, each its own change:

- delete `/var/lib/provisa-object-store/control-db`, `/root/.provisa/control-db-moved/` and any
  `pgdata.failed-*` directory on the coordinator;
- delete the dumps under `move/` in the backups bucket once the nightly dump has been restored once as
  a test;
- remove the object-store refusal from `control_db_setup` and this script, once no coordinator holds
  data in the old directory.
