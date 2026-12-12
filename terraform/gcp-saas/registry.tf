# The images cloud.provisa.dev runs (REQ-2006, THE CLOUD READS ITS IMAGES FROM GOOGLE CLOUD): the
# demo image the sandbox VM's tiers run and the two images of an engine pod, Trino and Zaychik.
# They are read from this project by the node accounts themselves, so no GitHub login and no public
# package is needed. The GitHub packages are where customers get a release's images.
#
#   provisa-demo:<commit sha>                  docker-image.yml, for each commit it builds on main
#   provisa-demo, provisa-trino-engine,        release-publish.yml, for each release
#   provisa-zaychik :<release tag>

locals {
  # scripts/cloud-node-lib.sh IMAGE_REGISTRY, and the two workflows that push, name the same.
  image_host     = "${var.region}-docker.pkg.dev"
  image_registry = "${local.image_host}/${var.project}/${google_artifact_registry_repository.images.repository_id}"
}

# Artifact Registry itself, and what exchanges a GitHub run's token for a Google one.
resource "google_project_service" "image_registry" {
  for_each = toset([
    "artifactregistry.googleapis.com",
    "iamcredentials.googleapis.com",
    "sts.googleapis.com",
  ])

  project = var.project
  service = each.value

  # As gke.tf's: another user of the API in the project keeps it.
  disable_on_destroy = false
}

# In the nodes' region, so a pull is not billed as traffic. Storage is: about 3.5 GB for each demo
# image, which shares next to no layer with the one before it, and main publishes about 15 a day.
#
# The cleanup policy removes every image over a day old but:
#   - the newest three of each package, so the newest commit and release can always be deployed;
#   - deployed-1..3, the images of the last three deploys (cloud-node-lib.sh keep_deployed_image);
#   - running-<tag>, the images of the engine pods up at the last deploy, however old
#     (keep_running_engine_images). An engine started since runs deployed-1's;
#   - installed, the release the nodes' startup scripts install (deploy-cloud-release.sh).
# A KEEP policy wins over a DELETE one.
resource "google_artifact_registry_repository" "images" {
  location      = var.region
  repository_id = "provisa"
  format        = "DOCKER"
  description   = "The images cloud.provisa.dev runs: the demo image and the engine pods' two."
  labels        = local.all_labels

  cleanup_policy_dry_run = false

  cleanup_policies {
    id     = "remove-after-a-day"
    action = "DELETE"
    condition {
      tag_state  = "ANY"
      older_than = "86400s"
    }
  }

  cleanup_policies {
    id     = "keep-in-use"
    action = "KEEP"
    condition {
      tag_state    = "TAGGED"
      tag_prefixes = ["deployed-", "installed", "running-"]
    }
  }

  cleanup_policies {
    id     = "keep-newest"
    action = "KEEP"
    most_recent_versions {
      keep_count = 3
    }
  }

  depends_on = [google_project_service.image_registry]
}

# The demo server's account. An engine node's holds the same role on the project (gke.tf).
resource "google_artifact_registry_repository_iam_member" "node_reader" {
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${google_service_account.provisa.email}"
}

# A deploy reads the engine images as the engine nodes do before it changes anything
# (cloud-node-lib.sh preflight_engine_images), with a token of their account: whoever applies this
# deployment is who deploys it. Owning the project does not grant it.
data "google_client_openid_userinfo" "operator" {}

resource "google_service_account_iam_member" "engine_image_check" {
  service_account_id = google_service_account.engine_node.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "user:${data.google_client_openid_userinfo.operator.email}"
}

# ── The workflows that push ─────────────────────────────────────────────────────
# A GitHub Actions run of this repository pushes with its own identity token (workload identity
# federation): no key exists to leak or rotate. It can push to this repository and nothing else.

resource "google_service_account" "image_push" {
  account_id   = "provisa-saas-image-push"
  display_name = "Provisa SaaS Image Push (GitHub Actions)"
}

resource "google_artifact_registry_repository_iam_member" "image_push" {
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${google_service_account.image_push.email}"
}

resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "provisa-github"
  display_name              = "GitHub Actions"

  depends_on = [google_project_service.image_registry]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github"
  display_name                       = "GitHub Actions"

  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
  }
  # GitHub signs every repository's tokens with the one issuer: without this any of them is let in.
  attribute_condition = "assertion.repository == '${var.github_repo}'"

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account_iam_member" "image_push" {
  service_account_id = google_service_account.image_push.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository/${var.github_repo}"
}
