resource "aws_ecr_repository" "api" {
  name                 = "${var.prefix}-api"
  image_tag_mutability = "MUTABLE"
  force_delete         = true

  image_scanning_configuration {
    scan_on_push = true
  }

  tags = {
    Name = "${var.prefix}-api"
  }
}

resource "aws_ecr_repository" "lambda" {
  name                 = "${var.prefix}-lambda"
  image_tag_mutability = "MUTABLE"
  force_delete         = true

  image_scanning_configuration {
    scan_on_push = true
  }

  tags = {
    Name = "${var.prefix}-lambda"
  }
}

# Terraform builds and pushes the images so a fresh `terraform apply` after
# `terraform destroy` rebuilds the whole stack. Destroy is a no-op; the ECR
# repositories use force_delete = true.
resource "null_resource" "push_api_image" {
  triggers = {
    repository_url = aws_ecr_repository.api.repository_url
    image_tag      = local.image_tag
    build_hash     = local.api_build_hash
    aws_region     = var.aws_region
  }

  provisioner "local-exec" {
    interpreter = ["/bin/bash", "-c"]
    command     = "\"${abspath("${path.module}/../scripts/build_push_image.sh")}\" \"${aws_ecr_repository.api.repository_url}\" \"${local.image_tag}\" \"${var.aws_region}\""
    working_dir = abspath("${path.module}/..")
  }

  depends_on = [aws_ecr_repository.api]
}

resource "null_resource" "push_lambda_image" {
  triggers = {
    repository_url = aws_ecr_repository.lambda.repository_url
    image_tag      = local.image_tag
    build_hash     = local.lambda_build_hash
    aws_region     = var.aws_region
  }

  provisioner "local-exec" {
    interpreter = ["/bin/bash", "-c"]
    command     = "\"${abspath("${path.module}/../scripts/build_push_lambda.sh")}\" \"${aws_ecr_repository.lambda.repository_url}\" \"${local.image_tag}\" \"${var.aws_region}\""
    working_dir = abspath("${path.module}/..")
  }

  depends_on = [aws_ecr_repository.lambda]
}
