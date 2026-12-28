terraform {
  required_version = ">= 1.6.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }

  # Bootstrap uses local state (bootstrap/terraform.tfstate, gitignored) so it
  # can create the remote state bucket, lock table and GitHub OIDC role.
  backend "local" {}
}
