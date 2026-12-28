resource "aws_db_subnet_group" "main" {
  name       = "${var.prefix}-db-subnets"
  subnet_ids = aws_subnet.private[*].id

  tags = {
    Name = "${var.prefix}-db-subnets"
  }
}

resource "aws_db_instance" "main" {
  identifier                  = "${var.prefix}-db"
  engine                      = "postgres"
  engine_version              = var.db_engine_version
  instance_class              = var.db_instance_class
  allocated_storage           = var.db_allocated_storage
  storage_type                = "gp3"
  storage_encrypted           = true
  publicly_accessible         = false
  db_subnet_group_name        = aws_db_subnet_group.main.name
  vpc_security_group_ids      = [aws_security_group.rds.id]
  username                    = var.db_username
  db_name                     = var.db_name
  manage_master_user_password = true
  multi_az                    = var.db_multi_az
  backup_retention_period     = var.db_backup_retention_period
  auto_minor_version_upgrade  = true
  apply_immediately           = true
  deletion_protection         = false
  skip_final_snapshot         = true

  tags = {
    Name = "${var.prefix}-db"
  }
}

# Non-secret runtime configuration. The DB password lives only in the
# RDS-managed Secrets Manager secret referenced by db_secret_arn.
resource "aws_ssm_parameter" "config" {
  for_each = {
    db_host               = aws_db_instance.main.address
    db_port               = "5432"
    db_name               = var.db_name
    db_secret_arn         = aws_db_instance.main.master_user_secret[0].secret_arn
    s3_attachments_bucket = aws_s3_bucket.attachments.bucket
    aws_region            = var.aws_region
  }

  name  = "${local.config_prefix}/${each.key}"
  type  = "String"
  tier  = "Standard"
  value = each.value

  tags = {
    Name = "${var.prefix}-config-${each.key}"
  }
}
