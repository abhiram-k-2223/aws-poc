variable "prefix" {
  description = "Same lowercase prefix used by the infra stack."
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
  description = "AWS region used for the state bucket and lock table."
  type        = string
}

variable "github_repo" {
  description = "GitHub repository allowed to deploy, in owner/repo form."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", var.github_repo))
    error_message = "github_repo must be in owner/repo form (no scheme or .git suffix)."
  }
}

variable "existing_oidc_provider_arn" {
  description = "Optional ARN of an existing GitHub Actions OIDC provider in this AWS account. Leave empty to create one."
  type        = string
  default     = ""
}
