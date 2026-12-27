terraform {
  required_version = ">= 1.6"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = ">= 3.6"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

locals {
  service_name = "expense-concierge"
  apis = [
    "aiplatform.googleapis.com",
    "run.googleapis.com",
    "artifactregistry.googleapis.com",
    "secretmanager.googleapis.com",
    "sqladmin.googleapis.com",
    "dlp.googleapis.com",
    "cloudtrace.googleapis.com",
    "logging.googleapis.com",
  ]
  runtime_roles = [
    "roles/aiplatform.user",
    "roles/secretmanager.secretAccessor",
    "roles/cloudsql.client",
    "roles/dlp.user",
    "roles/cloudtrace.agent",
    "roles/logging.logWriter",
  ]
}

# --- APIs -------------------------------------------------------------------
resource "google_project_service" "apis" {
  for_each           = toset(local.apis)
  service            = each.value
  disable_on_destroy = false
}

# --- Least-privilege runtime identity ---------------------------------------
resource "google_service_account" "agent" {
  account_id   = "expense-concierge-sa"
  display_name = "Expense Concierge runtime"
}

resource "google_project_iam_member" "agent_roles" {
  for_each = toset(local.runtime_roles)
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.agent.email}"
}

# --- Secrets (values are added out-of-band, never in code or state) ---------
resource "google_secret_manager_secret" "gemini_api_key" {
  secret_id = "gemini-api-key"
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

resource "random_password" "db" {
  length  = 32
  special = false
}

resource "google_secret_manager_secret" "session_db_url" {
  secret_id = "session-db-url"
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "session_db_url" {
  secret      = google_secret_manager_secret.session_db_url.id
  secret_data = "postgresql+asyncpg://${google_sql_user.agent.name}:${random_password.db.result}@/${google_sql_database.sessions.name}?host=/cloudsql/${google_sql_database_instance.sessions.connection_name}"
}

# --- Persistent session store (Cloud SQL for PostgreSQL) ---------------------
resource "google_sql_database_instance" "sessions" {
  name             = "expense-concierge-sessions"
  database_version = "POSTGRES_16"
  region           = var.region
  settings {
    tier              = var.db_tier
    availability_type = "ZONAL"
    backup_configuration {
      enabled = true
    }
    ip_configuration {
      ipv4_enabled = true
      ssl_mode     = "ENCRYPTED_ONLY"
    }
  }
  deletion_protection = var.deletion_protection
  depends_on          = [google_project_service.apis]
}

resource "google_sql_database" "sessions" {
  name     = "adk_sessions"
  instance = google_sql_database_instance.sessions.name
}

resource "google_sql_user" "agent" {
  name     = "expense_agent"
  instance = google_sql_database_instance.sessions.name
  password = random_password.db.result
}

# --- Container registry -----------------------------------------------------
resource "google_artifact_registry_repository" "agents" {
  repository_id = "agents"
  location      = var.region
  format        = "DOCKER"
  depends_on    = [google_project_service.apis]
}

# --- Cloud Run service hosting the ADK API server ----------------------------
resource "google_cloud_run_v2_service" "agent" {
  name     = local.service_name
  location = var.region
  # Publicly routable but IAM-protected: no allUsers invoker binding is created,
  # so callers need roles/run.invoker.
  ingress = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.agent.email
    scaling {
      min_instance_count = 0
      max_instance_count = 3
    }

    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [google_sql_database_instance.sessions.connection_name]
      }
    }

    containers {
      image = var.container_image
      ports {
        container_port = 8080
      }
      volume_mounts {
        name       = "cloudsql"
        mount_path = "/cloudsql"
      }

      env {
        name  = "GOOGLE_GENAI_USE_VERTEXAI"
        value = "true"
      }
      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      env {
        name  = "GOOGLE_CLOUD_LOCATION"
        value = var.model_location
      }
      env {
        name  = "USE_SECRET_MANAGER"
        value = "true"
      }
      env {
        name  = "USE_CLOUD_DLP"
        value = "true"
      }
      env {
        name  = "USE_CLOUD_TRACE"
        value = "true"
      }
      env {
        name = "SESSION_DB_URL"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.session_db_url.secret_id
            version = "latest"
          }
        }
      }
    }
  }

  depends_on = [google_project_iam_member.agent_roles, google_secret_manager_secret_version.session_db_url]
}
