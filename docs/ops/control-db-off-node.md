# Moving the cloud control database to Cloud SQL

Requirement: REQ-2421. cloud.provisa.dev keeps its accounts, orgs and models in the control-plane database. Until
this move it runs as the `control-db` container on the coordinator VM (`compose-control-db-1`,
`pgvector/pgvector:pg16`), with its data on the coordinator's object-store disk. A blue/green
release creates new coordinator and sandbox instances and tests them before the old ones stop, so
both generations must reach the same database at the same time. This runbook moves the database to
a Cloud SQL for PostgreSQL 16 instance once. Nothing in it runs without the maintainer's go.

## Choice and cost

Two ways off the node were compared. Prices are us-central1 on-demand list prices for the default
sizes. Check them against the Cloud SQL and Compute Engine pricing pages before the apply.

| | Cloud SQL (chosen) | Regional persistent disk |
|---|---|---|
| What runs | `db-custom-2-13312` (2 vCPU, 13 GB), Enterprise edition, zonal, 20 GB SSD, backups and point-in-time recovery | control-db stays a container on the coordinator; its data moves to a regional pd-balanced disk |
| Compute | about $127 a month (2 x $0.0413 + 13 x $0.0070 per hour, 730 hours) | none added: the coordinator's own |
| Storage | about $3.40 a month (20 GB at $0.17) plus backups at $0.08 per GB-month | about $4 a month (20 GB at $0.20) |
| Total | about $132 a month, billed whether the coordinator sleeps or not | about $4 a month |
| Blue/green step 2 (test the new instances on live data before cutover) | yes: any number of VMs sign in at once | no: a regional disk attaches read-write to one instance at a time, so the new coordinator gets the data only after the old one has stopped |
| Extensions | pgvector (`vector`), the one the control plane creates (`provisa/core/pgvector.py`), is available | the same image as today |

The regional disk is cheaper but cannot serve two coordinators at once, which is the reason the
database is moving at all. Cloud SQL is the recommendation.

The tier holds the 2,000 connections control-db is configured for: the sandbox tier's 1,728-connection
budget plus the coordinator's processes, as `tests/unit/test_sandbox_supervisor_deploy.py` checks. The
limit is read from `terraform/gcp-saas/control-db.compose.yml.tftpl`, so both sides use one number.
Watch the instance's memory and connection graphs in the Cloud SQL console during a busy demo hour
after the move. If the tier is too small, raise `cloudsql_tier`, which restarts the instance.

## What terraform changes

`terraform/gcp-saas` has a `control_db` variable, `"node"` by default.
`control_db = "cloudsql"` makes these changes:

- creates `google_sql_database_instance.control[0]` (`provisa-saas-control-db`), its `provisa`
  database and its `provisa` user, whose password is the control-db password
  (`random_password.db`);
- changes the coordinator's startup script: `CONFIG_DB_HOST` becomes the instance's private address
  and `control_db_setup` (the control-db compose and its nightly `pg_dump` timer) is no longer
  written;
- changes the sandbox VM's startup script: `CONFIG_DB_HOST` becomes the same private address.

A startup script runs only at a VM's next full boot (stop and start). A suspend and resume does not
run it. The apply restarts nothing, and the running stack keeps using control-db until the move
switches it. The firewall rule that lets the engine pods reach control-db stays, because the pods
use it until the switch.

## Steps

All commands run from a checkout of the release being deployed, with `gcloud` signed in to the
project.

1. Plan and read the plan. Only the additions and the two metadata changes above may appear:

   ```bash
   cd terraform/gcp-saas
   terraform plan -var control_db=cloudsql -out control-db.plan
   ```

2. Apply it, and set `control_db = "cloudsql"` in the deployment's tfvars so later applies keep it:

   ```bash
   terraform apply control-db.plan
   ```

3. Check, at once. This reads both databases and changes nothing: the Cloud SQL database must be
   empty and hold every extension control-db uses.

   ```bash
   scripts/move-control-db.sh check
   ```

4. Move. The site is down from the stop to the start; the dump and restore take most of it.

   ```bash
   scripts/move-control-db.sh move
   ```

   The script checks again and stops `provisa.service` on the coordinator and the sandbox VM. It
   starts control-db alone and waits until no client is connected. Every database on it is dumped to
   the object-store disk, copied to `gs://<project>-control-db-backups/move/` and restored into
   Cloud SQL. Then every table's row count, every schema's objects and the extension list are read
   on both sides and compared.

   When they match, the switch follows. `CONFIG_DB_HOST` names Cloud SQL on both VMs, the control-db
   compose goes to `/root/.provisa/control-db-moved/`, and the control-db container and its backup
   timer are removed. Both stacks start, and the script checks that the API signs in to Cloud SQL
   and that the site and `/health` answer.

   A failure before the switch starts the stack again on control-db, unchanged. The Cloud SQL
   database then holds a partial restore: drop and create it (step 7 of the recovery section) before
   the next attempt.

5. Verify by hand: sign in with an existing account, open its org, run a query, and walk the demos:

   ```bash
   scripts/deploy-cloud.sh verify-demos
   ```

## Rollback

Within the rollback window, before anything else is deleted:

```bash
scripts/move-control-db.sh rollback --discard-writes-since-move
cd terraform/gcp-saas
terraform apply -var control_db=node
```

The first command puts control-db back on both VMs with the data it held when the move stopped the
stack. Accounts, orgs and edits made on Cloud SQL since then are lost, which is what the flag says.
The apply restores the node-mode startup scripts before any VM's next full boot. Cloud SQL's
deletion protection keeps the instance.

## A full boot between the apply and the move

If a VM was stopped and started after step 2 and before step 4, its startup script wrote Cloud SQL's
address into `provisa.env`, and its app may have created tables in the empty Cloud SQL database.
`check` then refuses, naming the VM whose control DB is not control-db, or the database that is not
empty. To recover:

1. Point both VMs back at control-db (the sandbox VM reaches it at the coordinator's VPC address):

   ```bash
   . scripts/cloud-node-lib.sh   # in a shell with REPO and STAGE set, as deploy-cloud.sh sets them
   NODE=provisa-saas-coordinator set_node_env CONFIG_DB_HOST control-db
   NODE=provisa-saas-sandbox set_node_env CONFIG_DB_HOST "$(NODE=provisa-saas-coordinator node_vpc_address)"
   ```

2. Restart `provisa.service` on both VMs.
3. Empty the Cloud SQL database by dropping and creating it:

   ```bash
   gcloud sql databases delete provisa --instance provisa-saas-control-db
   gcloud sql databases create provisa --instance provisa-saas-control-db
   ```

4. Run `check` and `move` again.

## After the rollback window

These are follow-up jobs, each its own change:

- delete control-db's data directory (`/var/lib/provisa-object-store/control-db`) and
  `/root/.provisa/control-db-moved/` on the coordinator;
- delete the dumps under `move/` in the backups bucket once a Cloud SQL backup has been restored
  once as a test;
- remove the `"node"` mode from `terraform/gcp-saas` (`control_db_setup`, the control-db firewall
  rule, the nightly dump), from `scripts/deploy-cloud.sh` (`push_control_db`) and this script.
