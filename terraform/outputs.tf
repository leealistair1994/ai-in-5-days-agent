output "service_url" {
  description = "URL of the Cloud Run service."
  value       = google_cloud_run_v2_service.agent.uri
}

output "service_account_email" {
  description = "Runtime service account."
  value       = google_service_account.agent.email
}

output "sql_connection_name" {
  description = "Cloud SQL connection name for the session store."
  value       = google_sql_database_instance.sessions.connection_name
}
