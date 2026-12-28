output "alb_url" {
  description = "Public ALB base URL (HTTP)."
  value       = "http://${aws_lb.main.dns_name}"
}

output "cloudfront_url" {
  description = "CloudFront HTTPS URL for the frontend and /api/* and /health."
  value       = "https://${aws_cloudfront_distribution.frontend.domain_name}"
}

output "ecr_repository_name" {
  value = aws_ecr_repository.api.name
}

output "ecr_repository_url" {
  value = aws_ecr_repository.api.repository_url
}

output "lambda_ecr_repository_url" {
  value = aws_ecr_repository.lambda.repository_url
}

output "lambda_function_name" {
  value = aws_lambda_function.thumbnail.function_name
}

output "ecs_cluster_name" {
  value = aws_ecs_cluster.main.name
}

output "ecs_service_name" {
  value = aws_ecs_service.api.name
}

output "ecs_task_definition_family" {
  value = aws_ecs_task_definition.api.family
}

output "ecs_container_name" {
  value = "api"
}

output "target_group_arn" {
  value = aws_lb_target_group.api.arn
}

output "rds_address" {
  value = aws_db_instance.main.address
}

output "attachments_bucket_name" {
  value = aws_s3_bucket.attachments.bucket
}

output "frontend_bucket_name" {
  value = aws_s3_bucket.frontend.bucket
}

output "cloudfront_distribution_id" {
  value = aws_cloudfront_distribution.frontend.id
}

output "dashboard_name" {
  value = aws_cloudwatch_dashboard.main.dashboard_name
}

output "alarm_topic_arn" {
  value = aws_sns_topic.alarms.arn
}

output "config_param_prefix" {
  value = local.config_prefix
}
