# ── terraform/gcp-saas ─────────────────────────────────────────────────────────
# Multi-tenant, on-demand SaaS deployment of Provisa. Distinct from the enterprise
# module (terraform/gcp), which is a fixed single-tenant N-node cluster with postgres
# in the coordinator's compose stack. This module keeps the control plane in a
# control-db service on the control-plane VM and runs every federation engine on a GKE cluster (gke.tf) instead of on
# VMs -- there is no Trino on the control-plane VM and no worker MIG. Multitenancy is
# forced on (not a variable).

variable "project" {
  description = "GCP project ID"
  type        = string
}

variable "region" {
  description = "GCP region to deploy into"
  type        = string
  default     = "us-central1"
}

variable "zone" {
  description = "GCP zone for the control-plane VM and the (zonal) engine cluster"
  type        = string
  default     = "us-central1-a"
}

variable "provisa_version" {
  description = <<-EOT
    Provisa release version (e.g. v0.1.0-alpha.289). Must match a published GitHub
    release. The control-plane VM curls the matching AppImage, core image assets and
    trino-plugins tarball directly from that release at boot.
  EOT
  type        = string
}

variable "github_repo" {
  description = "Public GitHub repo (owner/name) the VMs curl release assets from at boot."
  type        = string
  default     = "simpleishard-llc/provisa"
}

variable "disk_gb" {
  description = "Boot disk size in GB for the control-plane VM."
  type        = number
  default     = 100
}

variable "network_cidr" {
  description = "CIDR block for the SaaS subnet."
  type        = string
  default     = "10.10.0.0/16"
}

variable "object_store_disk_gb" {
  description = "Size of the coordinator's object-store data disk, which holds the OTel Iceberg warehouse."
  type        = number
  default     = 100
}

variable "coordinator_internal_ip" {
  description = <<-DESC
    Fixed internal address for the coordinator, inside network_cidr. The engine pods read the
    OTel Iceberg tables from this node's MinIO, so the endpoint they are handed must be stable
    across a stop/start and must be known before the instance is created — its own startup
    script carries the endpoint, and an instance cannot reference its own assigned network_ip.
  DESC
  type        = string
  default     = "10.10.0.4"
}

# ── Engine cluster (REQ-1447) ───────────────────────────────────────────────────
# The pod and service ranges are ALIAS ranges on the node subnet, not a separate
# network. Pods therefore hold routable VPC addresses, which is what lets the
# control-plane VM dial a shard's pod directly from outside the cluster.
variable "pods_cidr" {
  description = "Secondary range on the node subnet for GKE pod IPs."
  type        = string
  default     = "10.20.0.0/14"
}

variable "services_cidr" {
  description = "Secondary range on the node subnet for GKE service (ClusterIP) addresses."
  type        = string
  default     = "10.24.0.0/20"
}

variable "engine_release_channel" {
  description = "GKE release channel for the engine cluster."
  type        = string
  default     = "REGULAR"

  validation {
    condition     = contains(["RAPID", "REGULAR", "STABLE"], var.engine_release_channel)
    error_message = "engine_release_channel must be RAPID, REGULAR or STABLE."
  }
}

variable "engine_cluster_mode" {
  description = <<-EOT
    Which engine-cluster topology to build: "autopilot" or "standard" (REQ-1465).

    autopilot — no node pools at all. Billing is per pod REQUEST, so a shard at zero
    replicas costs nothing, and GKE's own system Deployments are Google's problem
    rather than a node we keep alive. This is the launch shape: with nobody querying,
    the shared lane bills $0.

    standard — a small always-on Spot system pool carries GKE's system Deployments,
    and each shard gets its own pool autoscaling 0..1, tainted so nothing but that
    shard's pod can hold it up. Running is ~6% cheaper per shard-hour than Autopilot,
    against a fixed ~$11/mo for the system pool: the crossover is about 460 shard-hours
    a month (~15 hours a day). Switch after launch, once real duty cycle is known.

    Switching REPLACES the cluster — enable_autopilot is immutable, and so is
    dns_config. Both modes are applied and exercised the same way; the control plane
    itself changes only PROVISA_ENGINE_CLUSTER_MODE, which decides whether a shard pod
    carries a nodeSelector and toleration.
  EOT
  type        = string
  default     = "autopilot"

  validation {
    condition     = contains(["autopilot", "standard"], var.engine_cluster_mode)
    error_message = "engine_cluster_mode must be autopilot or standard."
  }
}

variable "engine_system_pool_machine_type" {
  description = <<-EOT
    standard mode only: the machine carrying GKE's system Deployments (kube-dns,
    metrics-server, konnectivity-agent, event-exporter, kube-state-metrics,
    gmp-operator). They are Deployments, not DaemonSets, so without a pool of their
    own they schedule onto a shard pool and keep it — and its bill — alive around the
    clock, which is exactly what made the first Standard build unable to rest at zero
    (REQ-1464). Spot, because a system pod rescheduling on preemption costs nothing
    that matters.
  EOT
  type        = string
  default     = "e2-small"
}

variable "shared_shard_machine_type" {
  description = <<-EOT
    standard mode only: the machine a shared-lane shard's pod lands on. Must fit the
    pod's requests (PROVISA_ENGINE_CPU / PROVISA_ENGINE_MEMORY_GIB, 6 vCPU / 24 GiB)
    with room for GKE's per-node agents.
  EOT
  type        = string
  default     = "e2-highmem-8"
}

variable "shared_shards" {
  description = <<-EOT
    standard mode only: the shared-lane shards to build pools for. Each gets a pool
    autoscaling 0..1, tainted and labelled provisa.dev/shard=<shard>, which is what the
    control plane's pod selector matches. Autopilot needs no equivalent — a shard there
    is only a Deployment.
  EOT
  type        = list(string)
  default     = ["shared_1"]
}

variable "engine_image" {
  description = <<-EOT
    Trino image every engine pod runs (docker/trino-engine.Dockerfile: Trino plus
    the Provisa connector plugins and the OpenTelemetry agent). One image serves
    both lanes — shared and Pro differ by placement and size, never by image
    (REQ-1447).
  EOT
  type        = string
}

variable "zaychik_image" {
  description = <<-EOT
    Arrow Flight SQL proxy image (zaychik/Dockerfile), run as a sidecar in every
    engine pod. Flight is a protocol the engine speaks, not a service of its own, so
    the proxy shares the coordinator's pod, address and lifetime (REQ-045, REQ-1448).
  EOT
  type        = string
}

# ── Coordinator (planner + TCP listeners + stateful singletons) ─────────────────
variable "coordinator_machine_type" {
  description = <<-EOT
    Machine type for the control-plane VM (it runs the control-db Postgres too).
    e2-standard-4 (4 vCPU, 16 GB, REQ-1335): the control DB serves the sandbox tier's
    template processes (REQ-2006) as well as visitor sandbox starts, and e2-standard-2
    starved on 2026-12-05 under 31 always-on template processes holding 1,116 of its
    1,440 connections. Step up to n2-standard-4 (the enterprise baseline) when paying
    concurrency exists.
  EOT
  type        = string
  default     = "e2-standard-4"
}

# ── Front door (always-free e2-micro: wake-on-hit + idle-suspend) ───────────────
variable "front_door_machine_type" {
  description = <<-EOT
    Machine type for the front-door proxy VM. e2-micro in us-central1/us-west1/
    us-east1 rides GCP's always-free tier (1 per billing account), making the
    wake-on-hit front effectively $0.
  EOT
  type        = string
  default     = "e2-micro"
}

variable "idle_stop_minutes" {
  description = <<-EOT
    Minutes of zero traffic across every protocol port before the front door suspends
    the coordinator (REQ-2006). The next hit on any port resumes it with its servers as
    they were (a stopped one, after a deploy, is started: a full boot); HTTPS surfaces
    get a waking page, raw TCP clients are held until the listener is up.
  EOT
  type        = number
  default     = 60
}

variable "front_door_boot_grace_minutes" {
  description = "Minimum minutes after a wake before the idle reaper may stop the coordinator."
  type        = number
  default     = 10
}

variable "front_door_status_port" {
  description = <<-EOT
    HTTPS port the front door serves its authenticated wake/verify API on
    (GET /status = coordinator state + per-port reachability; POST /wake = start).
    Bearer token in the front_door_status_token output. Served by the front door
    itself, so it answers even while the coordinator is stopped.
  EOT
  type        = number
  default     = 9443
}

# ── Data plane ──────────────────────────────────────────────────────────────────
# There is no worker MIG. Query execution is the cluster's (REQ-1447): a shard is a
# pod Autopilot sizes a node for, and capacity is added by shards, never by VMs
# joining the control plane's Trino. The autoscaled MIG, its instance template and
# its regional autoscaler are gone with the GCE engine tier.

# ── TLS / auth (parity with the enterprise module) ──────────────────────────────
# The certificate itself is in Secret Manager (secrets.tf), never a variable: a VM's metadata
# copy was rewritten at every boot, so an expired one came back with the next wake.
variable "tls_domain" {
  description = "The zone the wildcard certificate covers: *.<tls_domain> and <tls_domain> (REQ-1239, subdomain-per-org)."
  type        = string
}

variable "acme_email" {
  description = "The Let's Encrypt account contact the front door renews the certificate under."
  type        = string
}

variable "tls_renew_days" {
  description = "The front door renews the certificate once fewer than this many days remain on it (Let's Encrypt issues 90)."
  type        = number
  default     = 30
}

variable "auth_provider" {
  description = "Identity provider PROVISA_IDP: 'none', 'firebase', 'basic', 'keycloak', 'oauth', or 'oidc'. SaaS onboarding expects 'firebase'."
  type        = string
  default     = "firebase"
  validation {
    condition     = contains(["none", "firebase", "basic", "keycloak", "oauth", "oidc"], var.auth_provider)
    error_message = "auth_provider must be one of: none, firebase, basic, keycloak, oauth, oidc."
  }
}

variable "azure_tenant_id" {
  description = "Restrict Firebase Microsoft (Azure AD/Entra) sign-in to this tenant directory ID. Empty = 'common'."
  type        = string
  default     = ""
}

variable "firebase_project_id" {
  description = "Firebase project ID when auth_provider=firebase."
  type        = string
  default     = ""
}

variable "firebase_service_account_key" {
  description = "Firebase service-account JSON (or blank to use ADC on the node) when auth_provider=firebase."
  type        = string
  default     = ""
  sensitive   = true
}

variable "firebase_web_api_key" {
  description = "Firebase web app apiKey (VITE_FIREBASE_API_KEY) when auth_provider=firebase."
  type        = string
  default     = ""
}

variable "firebase_web_auth_domain" {
  description = "Firebase web app authDomain (VITE_FIREBASE_AUTH_DOMAIN), e.g. <project>.firebaseapp.com."
  type        = string
  default     = ""
}

variable "ssh_public_key" {
  description = "SSH public key for admin access (format: 'user:ssh-rsa ...'). Leave blank to disable SSH."
  type        = string
  default     = ""
}

variable "public_cidrs" {
  description = <<-EOT
    CIDRs allowed to reach the public protocol ports, and whose traffic wakes the coordinator
    and counts as activity for the idle reaper. cloud.provisa.dev and its demos are for the
    public, so this stays 0.0.0.0/0; a private deployment narrows it, and the two effects are
    deliberately the same list -- a client that cannot reach the coordinator must not be able to
    wake it or keep it awake either. Admin access is separate: ssh and the front door's status
    port take admin_cidr (and cloudflare_cidrs for the status port).
  EOT
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "cloudflare_cidrs" {
  description = <<-EOT
    Cloudflare's published IPv4 ranges (https://www.cloudflare.com/ips-v4), admitted to the
    front door's status port beside admin_cidr: the Stripe Worker (workers/stripe-hooks) calls
    GET /status and POST /wake from them. Re-read the list when Cloudflare publishes a change.
  EOT
  type        = list(string)
  default = [
    "173.245.48.0/20",
    "103.21.244.0/22",
    "103.22.200.0/22",
    "103.31.4.0/22",
    "141.101.64.0/18",
    "108.162.192.0/18",
    "190.93.240.0/20",
    "188.114.96.0/20",
    "197.234.240.0/22",
    "198.41.128.0/17",
    "162.158.0.0/15",
    "104.16.0.0/13",
    "104.24.0.0/14",
    "172.64.0.0/13",
    "131.0.72.0/22",
  ]
}

variable "admin_cidr" {
  description = "The admin's CIDR: SSH (beside IAP) and the front door's status port. Leave blank to disable SSH."
  type        = string
  default     = ""
}

variable "labels" {
  description = "Additional labels applied to all resources."
  type        = map(string)
  default     = {}
}

# ── Protocol surfaces (opt-in wire protocols; same contract as enterprise) ───────
variable "enable_pgwire" {
  description = "Expose the Postgres wire protocol (port 5439)."
  type        = bool
  default     = true
}

variable "enable_bolt" {
  description = "Expose the Neo4j Bolt protocol (port 7687)."
  type        = bool
  default     = true
}

variable "enable_mcp" {
  description = "Expose the MCP server (port 8009)."
  type        = bool
  default     = true
}

variable "enable_grpc" {
  description = "Expose the gRPC API (port 50051)."
  type        = bool
  default     = true
}

variable "mcp_role" {
  description = "Role the MCP server runs queries as when enable_mcp=true."
  type        = string
  default     = "admin"
}

# ── Deployment choices (parity with the enterprise module) ──────────────────────
variable "obs_mode" {
  description = "Observability: 'none', 'docker' (bundled Grafana/Prometheus), or 'collector' (export OTLP to otlp_endpoint)."
  type        = string
  default     = "none"
  validation {
    condition     = contains(["none", "docker", "collector"], var.obs_mode)
    error_message = "obs_mode must be one of: none, docker, collector."
  }
}

variable "otlp_endpoint" {
  description = "OTLP collector endpoint when obs_mode=collector."
  type        = string
  default     = ""
}

variable "install_demo" {
  description = "Seed the demo dataset into the platform default org at first launch."
  type        = bool
  default     = false
}

# REQ-125: break-glass superuser. The IdP owns every ordinary login on this deployment, so
# without this account there is no credential that reaches the API when the IdP is unreachable
# or a token cannot be minted — and no way for the deploy script to prove the engine path.
# Blank leaves the account unconfigured, which is the enterprise default.
variable "superuser_username" {
  description = "Break-glass superuser name (REQ-125). Blank leaves the account off."
  type        = string
  default     = ""
}

variable "superuser_password" {
  description = "Break-glass superuser password (REQ-125). Blank leaves the account off."
  type        = string
  default     = ""
  sensitive   = true
}

# REQ-1330: outbound transactional mail (org invites). SaaS-only; delivered through
# the EmailSender port's Resend adapter, sending as mail_from_address with SPF/DKIM
# on its domain. Inbound MX for the domain stays with the operator's mailbox host.
variable "email_api_key" {
  description = "Resend API key for outbound invite mail. Blank leaves delivery refusing with a named error; invites still work as links."
  type        = string
  default     = ""
  sensitive   = true
}

# REQ-2379: the live govdata demos (gleif among them) read AskAmerica live, at demo run time, on
# the sandbox tier; their configs reference the key as ${env:ASKAMERICA_API_KEY}. No default: a
# deployment that runs the sandbox tier states it, and a tier started without it refuses those
# demos naming the variable.
variable "askamerica_api_key" {
  description = "AskAmerica API key the sandbox tier's live govdata demos read with (ASKAMERICA_API_KEY)."
  type        = string
  sensitive   = true
}

variable "encryption_key" {
  # REQ-918 (amended 2026-12-20, ONE DEPLOYMENT KEY OUTSIDE THE VMS): the deployment's master
  # encryption key, stored in Secret Manager (secrets.tf) and read by every VM of every release
  # slot at boot as PROVISA_ENCRYPTION_KEY. Set at apply time (TF_VAR_encryption_key), never in a
  # committed file: for cloud-dev it is the key the control plane's recorded fingerprint names
  # (docs/ops/release-deploy.md, "The deployment's encryption key").
  description = "The deployment's master encryption key: 32 bytes, base64 (PROVISA_ENCRYPTION_KEY)."
  type        = string
  sensitive   = true
  validation {
    # 32 bytes in standard base64 is 43 characters and one "=" (generate_master_key_b64).
    condition     = can(regex("^[A-Za-z0-9+/]{43}=$", var.encryption_key))
    error_message = "encryption_key must be a 32-byte key in standard base64 (44 characters ending in \"=\")."
  }
}

variable "mail_from_address" {
  description = "Sender for outbound invite mail."
  type        = string
  default     = "invites@provisa.dev"
}

variable "mail_base_url" {
  description = "Public origin of the UI used in invite redemption links. Blank derives https://cloud.<dns_zone>, the record dns.tf creates; set it only when the UI is reached at some other origin."
  type        = string
  default     = ""
}

# ── Public DNS (see dns.tf) ────────────────────────────────────────────────────
# The subdomain-per-org model needs `cloud.<zone>` and `*.<zone>` pointing at the shared
# front-door IP. Blank leaves DNS entirely alone, for a domain hosted somewhere other than
# Cloudflare or managed by hand.

variable "dns_zone" {
  description = "Cloudflare zone to manage the control-plane and org-wildcard A records in (e.g. provisa.dev). Blank = terraform manages no DNS."
  type        = string
  default     = ""
}

variable "cloudflare_api_token" {
  description = "Cloudflare API token scoped Zone.DNS:Edit on dns_zone. Required only when dns_zone is set."
  type        = string
  default     = ""
  sensitive   = true
}

variable "dns_ttl" {
  description = "TTL for the managed A records. Short by design: the shared IP is the only thing every protocol resolves through, so a re-IP must propagate fast."
  type        = number
  default     = 300
}

# ── Sandbox VM (REQ-2006) ───────────────────────────────────────────────────────

variable "sandbox_vm" {
  description = <<-DESC
    Run the sandbox tier -- the demo sandboxes and the demos' own stores -- on a VM of its own
    (sandbox.tf) instead of on the coordinator. It reaches the coordinator's control-plane
    database, redis and minio by the coordinator's internal address, so the coordinator is awake
    whenever it is; it stops itself after sandbox_idle_stop_minutes with no sandbox used, and the
    coordinator's UI server starts it again on the next demo request.
  DESC
  type        = bool
  default     = false
}

variable "sandbox_machine_type" {
  description = <<-DESC
    Machine type of the sandbox VM. Measured on cloud-dev (2026-10-16): the tier ~0.6 GB, the
    sonnets embedding model 0.46 GB, one shared files connector ~0.55 GB, the demos' stores
    ~2 GB (the reviews demo's Elasticsearch, Neo4j and MongoDB most of it), 10-50 MB per open
    sandbox -- ~4.5 GB for ten sandboxes, with a 12 GB host-memory spike seen at warm-up not
    yet explained. e2-highmem-2 (2 vCPU, 16 GB) holds that with room.
  DESC
  type        = string
  default     = "e2-highmem-2"
}

variable "sandbox_internal_ip" {
  description = "Fixed internal address for the sandbox VM, inside network_cidr: the coordinator's UI server reaches the tier there."
  type        = string
  default     = "10.10.0.5"
}

variable "sandbox_disk_gb" {
  description = "Boot disk of the sandbox VM: the image, the demo bundles, the templates and the sandboxes' folders. Read when the VM is created; an existing VM's disk is grown with gcloud compute disks resize, which replaces nothing."
  type        = number
  default     = 100
}

variable "sandbox_idle_stop_minutes" {
  description = "Minutes with no sandbox used after which the sandbox VM stops itself."
  type        = number
  default     = 30
}

# front-door/cost_guard.py: hard limits, whatever keeps a VM awake.
variable "coordinator_daily_max_hours" {
  description = "Hours the coordinator may run in any 24; past it the cost guard suspends it."
  type        = number
  default     = 8
}

variable "sandbox_daily_max_hours" {
  description = "Hours the sandbox VM may run in any 24; past it the cost guard suspends it."
  type        = number
  default     = 6
}

variable "other_vm_max_hours" {
  description = "Hours any other VM of the project may be up in one go; past it the cost guard stops it."
  type        = number
  default     = 4
}

# ── Control-plane database disk (REQ-2421: off the boot disk, so accounts and orgs outlive an instance) ──
variable "control_db_disk_gb" {
  description = <<-EOT
    Size of the control-plane DB's own pd-balanced disk (google_compute_disk.control_db). It costs
    about $1.00 a month at 10 GB ($0.10 per GB-month, us-central1 list price), billed whether the
    coordinator runs or sleeps. A blue/green release adds a snapshot ($0.05 per GB-month of data
    held, regional) and a disk made from it, both deleted at cutover: cents per release. Grown in
    place (resize2fs on the node); never shrunk.
  EOT
  type        = number
  default     = 10
}

# ── Release slots (REQ-2421: a release deploys blue/green to new instances) ─────
variable "coordinator_slots" {
  description = <<-EOT
    The coordinator and sandbox VM pairs, one per release slot (slots.tf), keyed by slot. Written by
    scripts/deploy-cloud.sh release into blue-green.auto.tfvars.json beside the state; never by hand.
    Empty means the pair built before blue/green alone, the slot "base" (provisa-saas-coordinator,
    provisa-saas-sandbox, on provisa_version). A release adds its own slot (named for its tag:
    v0.1.0-alpha.519 is v0-1-0-alpha-519), tests it, makes it active_slot and deletes the old one.
    A field left out takes the module's own: provisa_version, and the control DB's and the object
    store's real disks. A release slot names the test copies it is created on instead; the disks
    themselves move to it at cutover (scripts/cloud-node-lib.sh coordinator_disks_cutover).
    engine_namespace is the namespace of the slot's engines (gke.tf): a release slot's own; left out,
    provisa-engines, where every slot's were before each had one.
  EOT
  type = map(object({
    provisa_version   = optional(string)
    control_db_disk   = optional(string)
    object_store_disk = optional(string)
    engine_namespace  = optional(string)
  }))
  default = {}
}

variable "active_slot" {
  description = "The slot of coordinator_slots the front door sends every request to (REQ-2421)."
  type        = string
  default     = "base"
}
