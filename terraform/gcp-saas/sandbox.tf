# The sandbox tier on a VM of its own (REQ-2006), when var.sandbox_vm: the demo sandboxes and
# the demos' stores, whose memory (measured in variables.tf, sandbox_machine_type) once ran the
# coordinator out of it. The same release and the same control-plane compose as the coordinator,
# with the "sandbox" profile alone (packaging/linux/first-launch.sh): the tier reaches the
# coordinator's control-plane database, redis and minio at its internal address, and the
# coordinator's UI server reaches the tier at this VM's.
#
# The VM suspends itself once no sandbox has been used for sandbox_idle_stop_minutes
# (provisa.scheduler.jobs.stop_idle_sandbox_vm): suspended it keeps its memory, so its servers and
# their built demo templates resume as they were in seconds instead of booting and seeding again.
# The front door resumes it beside the coordinator when a request for a demo wakes that
# (front-door/proxy.py), and the UI server when a request for the tier finds it down
# (provisa/sandbox_wake.py), both through the Compute API, the UI server as the node service
# account, on this instance only.

locals {
  sandbox_instance_name = "provisa-saas-sandbox"
  sandbox_instance_path = "projects/${var.project}/zones/${var.zone}/instances/${local.sandbox_instance_name}"
  coordinator_ip        = google_compute_address.coordinator_internal.address

  # With the sandbox VM, the coordinator runs the control plane alone and its UI server sends
  # the tier's requests there, starting the VM when it finds it down. Without it the coordinator
  # runs both profiles, as it always has, and is given what the tier is (sandbox_tier_exports).
  coordinator_sandbox_exports    = var.sandbox_vm ? local.coordinator_sandbox_vm_exports : local.sandbox_tier_exports
  coordinator_sandbox_vm_exports = <<-SHELL
    export COMPOSE_PROFILES=control
    export PROVISA_SANDBOX_SUPERVISOR_URL="https://${var.sandbox_internal_ip}:8000"
    export PROVISA_SANDBOX_REGIONS_NODES="us=https://${var.sandbox_internal_ip}:8100,warehouse=https://${var.sandbox_internal_ip}:8101"
    export PROVISA_SANDBOX_INSTANCE="${local.sandbox_instance_path}"
  SHELL

  # What the sandbox tier itself is given, wherever it runs: on the sandbox VM, or on the
  # coordinator when it runs both profiles. REQ-2379: the live govdata demos' AskAmerica key,
  # persisted into provisa.env by first-launch and forwarded to the tier's containers.
  sandbox_tier_exports = <<-SHELL
    export ASKAMERICA_API_KEY='${var.askamerica_api_key}'
  SHELL

  # The demo stores (REQ-2006, amended 2026-12-05): scripts/demo_stores.py, the shared stores'
  # compose file, their settings and their one oneshot unit, installed from the repo by the startup
  # script; deploy-cloud.sh refreshes them between its runs. The unit starts every demo's stores once
  # at each start of the node, after the tier's containers (provisa.service), from the bundles baked
  # into the demo image the tier runs: there is no sync, timer, path unit, on-demand start or pull.
  # Started by the script too, once the stack is up: a unit enabled while the VM boots does not
  # start until the next boot.
  # REQ-2006 (THE DEMO TIER IS A CONTAINER IMAGE): the sandbox and regions tiers run the release's
  # demo image, the app image with its demo bundles and prepared templates baked in, published by
  # the release beside the engine image and read from this project's registry as the VM's own
  # account (registry.tf). Pulled before the stack starts and named for the tiers'
  # services in a compose extension of its own (scripts/provisa reads every
  # extensions/*/docker-compose.*.yml), which each boot rewrites for the release installed. A
  # deploy of source (scripts/deploy-cloud.sh) names its commit's demo image in its overlay
  # extension, read after this one, and a release install removes that overlay.
  sandbox_demo_image         = "${local.image_registry}/provisa-demo:${var.provisa_version}"
  sandbox_demo_image_ext     = "/root/.provisa/extensions/demo-image/docker-compose.demo-image.yml"
  sandbox_demo_image_install = <<-SHELL
    gcloud auth configure-docker ${local.image_host} --quiet
    docker pull --quiet ${local.sandbox_demo_image}
    install -d ${dirname(local.sandbox_demo_image_ext)}
    cat > ${local.sandbox_demo_image_ext} <<'YAML'
    services:
      provisa-sandbox:
        image: ${local.sandbox_demo_image}
      provisa-sandbox-regions:
        image: ${local.sandbox_demo_image}
      provisa-sandbox-regions-warehouse:
        image: ${local.sandbox_demo_image}
    YAML
  SHELL

  sandbox_demo_stores = <<-SHELL
    install -d /root/.provisa/bin
    echo '${base64encode(file("${path.module}/../../scripts/demo_stores.py"))}' | base64 -d > /root/.provisa/bin/demo_stores.py
    echo '${base64encode(file("${path.module}/../../packaging/linux/demo-stores/docker-compose.shared.yml"))}' | base64 -d > /root/.provisa/bin/demo-stores-shared.yml
    echo '${base64encode(file("${path.module}/../../packaging/linux/demo-stores/demo-stores.env"))}' | base64 -d > /root/.provisa/demo-stores.env
    echo '${base64encode(file("${path.module}/../../packaging/linux/demo-stores/provisa-demo-stores.service"))}' | base64 -d > /etc/systemd/system/provisa-demo-stores.service
    systemctl daemon-reload
    systemctl enable provisa-demo-stores.service
  SHELL
}

resource "google_compute_address" "sandbox_internal" {
  count        = var.sandbox_vm ? 1 : 0
  name         = "provisa-saas-sandbox-internal"
  region       = var.region
  subnetwork   = google_compute_subnetwork.nodes.id
  address_type = "INTERNAL"
  address      = var.sandbox_internal_ip
}

resource "google_compute_instance" "sandbox" {
  count        = var.sandbox_vm ? 1 : 0
  name         = local.sandbox_instance_name
  machine_type = var.sandbox_machine_type
  zone         = var.zone
  # The coordinator's tag: intra_cluster admits each to the other (the database, redis and minio
  # one way, the tier the other).
  tags   = ["provisa-saas-node"]
  labels = merge(local.all_labels, { role = "sandbox" })

  boot_disk {
    initialize_params {
      image = "ubuntu-os-cloud/ubuntu-2204-lts"
      size  = var.sandbox_disk_gb
      type  = "pd-standard"
    }
  }

  network_interface {
    subnetwork = google_compute_subnetwork.nodes.id
    network_ip = google_compute_address.sandbox_internal[0].address
    # Outbound only: the demo stores' images are pulled from their registries. Nothing
    # outside the VPC reaches it; every request comes through the coordinator's UI server.
    access_config {}
  }

  service_account {
    email  = google_service_account.provisa.email
    scopes = ["cloud-platform"]
  }

  # Its certificate is read from Secret Manager (secrets.tf) and its demo image from the registry
  # at boot.
  depends_on = [
    google_secret_manager_secret_iam_member.tls_reader,
    google_artifact_registry_repository_iam_member.node_reader,
  ]

  # It suspends itself and the coordinator resumes it; terraform must not undo either.
  desired_status = null

  lifecycle {
    # The provider forces a new VM for any change of this size: sandbox_disk_gb (variables.tf).
    ignore_changes = [boot_disk[0].initialize_params[0].size]
  }

  metadata = merge(local.metadata_ssh, {
    startup-script = <<-SHELL
      ${local.base_startup}
      ${local.external_db_exports}
      ${local.store_credential_exports}
      ${local.engine_cluster_exports}
      ${local.sandbox_tier_exports}
      # The sandbox tier alone, against the coordinator's control plane.
      export COMPOSE_PROFILES=sandbox
      export CONFIG_DB_HOST="${local.coordinator_ip}"
      export PROVISA_REDIS_HOST="${local.coordinator_ip}"
      export PROVISA_MINIO_HOST="${local.coordinator_ip}"
      # Interpolated by the compose for the control profile's minio, which does not run here.
      export PROVISA_OBJECT_STORE_DIR=/var/lib/provisa-object-store
      # The tier's port on this VM's VPC address, where the coordinator's UI server reaches it.
      export PROVISA_SANDBOX_PUBLISH="${var.sandbox_internal_ip}:8000"
      # Its children's ports (a process per template and per sandbox), likewise.
      export PROVISA_SANDBOX_BIND_IP="${var.sandbox_internal_ip}"
      # REQ-2068: the regions sandbox tier's, likewise.
      export PROVISA_SANDBOX_REGIONS_PUBLISH="${var.sandbox_internal_ip}:8100"
      export PROVISA_SANDBOX_REGIONS_WAREHOUSE_PUBLISH="${var.sandbox_internal_ip}:8101"
      export PROVISA_SANDBOX_INSTANCE="${local.sandbox_instance_path}"
      export PROVISA_SANDBOX_IDLE_STOP_SECONDS="${var.sandbox_idle_stop_minutes * 60}"
      ${local.sandbox_demo_stores}
      ${local.sandbox_demo_image_install}
      /opt/Provisa.AppImage \
        --non-interactive \
        --role control-plane \
        --ram-gb 0
      systemctl start --no-block provisa-demo-stores.service
      echo "$startup_sha" > "$startup_done"
    SHELL
  })
}

resource "google_project_iam_custom_role" "sandbox_power" {
  count       = var.sandbox_vm ? 1 : 0
  role_id     = "provisaSaasSandboxPower"
  title       = "Provisa SaaS sandbox VM power"
  description = "Start, suspend, resume and read the sandbox VM: the coordinator wakes it, it suspends itself."
  permissions = [
    "compute.instances.get",
    "compute.instances.start",
    "compute.instances.stop",
    "compute.instances.suspend",
    "compute.instances.resume",
  ]
}

resource "google_compute_instance_iam_member" "sandbox_power" {
  count         = var.sandbox_vm ? 1 : 0
  project       = var.project
  zone          = var.zone
  instance_name = google_compute_instance.sandbox[0].name
  role          = google_project_iam_custom_role.sandbox_power[0].id
  member        = "serviceAccount:${google_service_account.provisa.email}"
}
