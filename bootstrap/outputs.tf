output "state_bucket_name" {
  description = "S3 bucket for the infra Terraform remote state."
  value       = aws_s3_bucket.tfstate.bucket
}

output "lock_table_name" {
  description = "DynamoDB table used for Terraform state locking."
  value       = aws_dynamodb_table.tflock.name
}

output "github_deploy_role_arn" {
  description = "Set as the GitHub repository secret AWS_ROLE_ARN."
  value       = aws_iam_role.github_deploy.arn
}

output "oidc_provider_arn" {
  description = "GitHub Actions OIDC provider ARN in use."
  value       = local.oidc_provider_arn
}
