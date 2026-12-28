variable "prefix" {
  description = "Short lowercase prefix applied to every resource name (must be unique per fresher in the shared account)."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{0,22}[a-z0-9]$", var.prefix))
    error_message = "prefix must be 2-24 characters, start with a letter, contain only lowercase letters, digits and hyphens, and end with a letter or digit."
  }
}

variable "owner" {
  description = "Owner tag value (your name)."
  type        = string
}

variable "cost_center" {
  description = "CostCenter tag value (cost centre or batch code)."
  type        = string
}

variable "environment" {
  description = "Environment tag value."
  type        = string
  default     = "dev"
}

variable "aws_region" {
  description = "AWS region to deploy into."
  type        = string
}

variable "alarm_email" {
  description = "Email address subscribed to the CloudWatch alarm SNS topic. Must be confirmed after apply."
  type        = string

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.alarm_email))
    error_message = "alarm_email must be a valid email address."
  }
}

variable "vpc_cidr" {
  description = "VPC CIDR block."
  type        = string
  default     = "10.20.0.0/16"
}

variable "public_subnet_cidrs" {
  description = "Two public subnet CIDRs, one per AZ (ALB only)."
  type        = list(string)
  default     = ["10.20.1.0/24", "10.20.2.0/24"]

  validation {
    condition     = length(var.public_subnet_cidrs) == 2
    error_message = "public_subnet_cidrs must contain exactly two CIDRs."
  }
}

variable "private_subnet_cidrs" {
  description = "Two private subnet CIDRs, one per AZ (ECS tasks, RDS, VPC endpoints)."
  type        = list(string)
  default     = ["10.20.101.0/24", "10.20.102.0/24"]

  validation {
    condition     = length(var.private_subnet_cidrs) == 2
    error_message = "private_subnet_cidrs must contain exactly two CIDRs."
  }
}

variable "image_tag" {
  description = "Override image tag for API and Lambda images. Empty string uses the full git commit SHA."
  type        = string
  default     = ""

  validation {
    condition     = var.image_tag != "latest" && lower(var.image_tag) != "latest"
    error_message = "image_tag must not be latest; use the git commit SHA or an explicit immutable tag."
  }
}

variable "desired_count" {
  description = "Number of ECS API tasks."
  type        = number
  default     = 1

  validation {
    condition     = var.desired_count >= 1 && var.desired_count <= 4
    error_message = "desired_count must be between 1 and 4."
  }
}

variable "api_cpu" {
  description = "Fargate task CPU units for the API task."
  type        = number
  default     = 256
}

variable "api_memory" {
  description = "Fargate task memory (MiB) for the API task."
  type        = number
  default     = 512
}

variable "db_instance_class" {
  description = "RDS instance class."
  type        = string
  default     = "db.t4g.micro"
}

variable "db_engine_version" {
  description = "RDS PostgreSQL engine version."
  type        = string
  default     = "16"
}

variable "db_allocated_storage" {
  description = "RDS allocated storage in GiB."
  type        = number
  default     = 20
}

variable "db_backup_retention_period" {
  description = "RDS automated backup retention in days (must be non-zero)."
  type        = number
  default     = 7

  validation {
    condition     = var.db_backup_retention_period >= 1 && var.db_backup_retention_period <= 35
    error_message = "db_backup_retention_period must be between 1 and 35 days."
  }
}

variable "db_multi_az" {
  description = "Enable Multi-AZ for RDS (default off to control cost)."
  type        = bool
  default     = false
}

variable "db_name" {
  description = "PostgreSQL database name."
  type        = string
  default     = "ticketdesk"
}

variable "db_username" {
  description = "RDS master username; the password is managed by RDS in Secrets Manager."
  type        = string
  default     = "ticketdesk"
}

variable "log_retention_days" {
  description = "CloudWatch log retention in days."
  type        = number
  default     = 7
}
