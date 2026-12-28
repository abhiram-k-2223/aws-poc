data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

data "aws_availability_zones" "available" {
  state = "available"
}

data "external" "git_sha" {
  count   = var.image_tag == "" ? 1 : 0
  program = ["bash", "${path.module}/../scripts/git_sha.sh"]
}

locals {
  account_id    = data.aws_caller_identity.current.account_id
  partition     = data.aws_partition.current.partition
  azs           = slice(data.aws_availability_zones.available.names, 0, 2)
  config_prefix = "/${var.prefix}/config"
  image_tag     = var.image_tag != "" ? var.image_tag : data.external.git_sha[0].result.sha
  frontend_dir  = "${path.module}/../frontend"

  api_build_hash = sha256(join("", concat(
    [
      filesha256("${path.module}/../Dockerfile"),
      filesha256("${path.module}/../.dockerignore"),
    ],
    [for f in sort(fileset("${path.module}/..", "app/*.py")) : filesha256("${path.module}/../${f}")],
    [for f in sort(fileset("${path.module}/..", "app/migrations/*.sql")) : filesha256("${path.module}/../${f}")],
    [for f in sort(fileset("${path.module}/..", "frontend/*")) : filesha256("${path.module}/../${f}")],
  )))

  lambda_build_hash = sha256(join("", [
    filesha256("${path.module}/../lambda/Dockerfile"),
    filesha256("${path.module}/../lambda/lambda_function.py"),
    filesha256("${path.module}/../lambda/requirements.txt"),
  ]))
}
