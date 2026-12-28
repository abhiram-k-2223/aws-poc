resource "aws_cloudwatch_log_group" "lambda" {
  name              = "/aws/lambda/${var.prefix}-thumbnail"
  retention_in_days = var.log_retention_days

  tags = {
    Name = "${var.prefix}-thumbnail-logs"
  }
}

data "aws_iam_policy_document" "lambda_assume" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda_execution" {
  name               = "${var.prefix}-thumbnail-role"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json

  tags = {
    Name = "${var.prefix}-thumbnail-role"
  }
}

data "aws_iam_policy_document" "lambda_execution" {
  statement {
    sid       = "WriteLambdaLogs"
    effect    = "Allow"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.lambda.arn}:log-stream:*"]
  }

  statement {
    sid       = "ReadUploadedAttachment"
    effect    = "Allow"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.attachments.arn}/attachments/*"]
  }

  statement {
    sid       = "WriteThumbnail"
    effect    = "Allow"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.attachments.arn}/thumbnails/*"]
  }
}

resource "aws_iam_role_policy" "lambda_execution" {
  name   = "${var.prefix}-thumbnail-policy"
  role   = aws_iam_role.lambda_execution.id
  policy = data.aws_iam_policy_document.lambda_execution.json
}

resource "aws_lambda_function" "thumbnail" {
  function_name = "${var.prefix}-thumbnail"
  role          = aws_iam_role.lambda_execution.arn
  package_type  = "Image"
  image_uri     = "${aws_ecr_repository.lambda.repository_url}:${local.image_tag}"
  memory_size   = 512
  timeout       = 30
  architectures = ["x86_64"]

  tags = {
    Name = "${var.prefix}-thumbnail"
  }

  depends_on = [
    null_resource.push_lambda_image,
    aws_iam_role_policy.lambda_execution,
  ]
}

resource "aws_lambda_permission" "allow_s3" {
  statement_id  = "AllowS3Invoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.thumbnail.function_name
  principal     = "s3.amazonaws.com"
  source_arn    = aws_s3_bucket.attachments.arn
}
