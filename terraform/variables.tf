variable "project_id" {
  description = "Google Cloud project ID to deploy into."
  type        = string
}

variable "region" {
  description = "Region for Cloud Run, Cloud SQL and Artifact Registry."
  type        = string
  default     = "europe-west2"
}

variable "model_location" {
  description = "Vertex AI location used for Gemini models."
  type        = string
  default     = "global"
}

variable "container_image" {
  description = "Container image for the agent, e.g. europe-west2-docker.pkg.dev/PROJECT/agents/expense-concierge:TAG."
  type        = string
}

variable "db_tier" {
  description = "Cloud SQL machine tier."
  type        = string
  default     = "db-f1-micro"
}

variable "deletion_protection" {
  description = "Protect the Cloud SQL instance from accidental deletion."
  type        = bool
  default     = true
}
