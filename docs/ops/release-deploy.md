# Deploying a release to cloud.provisa.dev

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

## The release's check of the key

`scripts/deploy-cloud.sh release <tag>` checks the key once the old coordinator is awake, before the new slot is created. The key in
the Secret Manager secret `provisa-encryption-key` must be the key whose fingerprint the active
control plane records. A mismatch stops the release with both fingerprints and creates nothing. A
control plane that records no key yet passes, and the new slot's first stored secret records the key
it was given.
