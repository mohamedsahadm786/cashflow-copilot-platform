# Managed data services replace platform-dev's in-cluster ones (ADR-037's cloud swap):
# RDS PostgreSQL (instead of CloudNativePG), ElastiCache Valkey (instead of our Redis
# StatefulSet), S3 (instead of RustFS). Only the cluster's nodes (and so its pods) reach
# them, on their one port each.

# ------------------------------------------------------------------ security groups
resource "aws_security_group" "db" {
  name        = "${local.name}-db"
  description = "RDS PostgreSQL: 5432 from the EKS nodes only"
  vpc_id      = module.vpc.vpc_id

  tags = {
    Name = "${local.name}-db"
  }
}

resource "aws_vpc_security_group_ingress_rule" "db_from_nodes" {
  security_group_id            = aws_security_group.db.id
  description                  = "PostgreSQL from EKS nodes and pods (VPC CNI)"
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = module.eks.node_security_group_id
}

resource "aws_security_group" "cache" {
  name        = "${local.name}-cache"
  description = "ElastiCache Valkey: 6379 (TLS) from the EKS nodes only"
  vpc_id      = module.vpc.vpc_id

  tags = {
    Name = "${local.name}-cache"
  }
}

resource "aws_vpc_security_group_ingress_rule" "cache_from_nodes" {
  security_group_id            = aws_security_group.cache.id
  description                  = "Valkey (TLS) from EKS nodes and pods (VPC CNI)"
  ip_protocol                  = "tcp"
  from_port                    = 6379
  to_port                      = 6379
  referenced_security_group_id = module.eks.node_security_group_id
}

# No egress rules on either group: a database never opens connections out.

# ------------------------------------------------------------------ RDS PostgreSQL 18.7
resource "aws_db_parameter_group" "pg" {
  name        = "${local.name}-pg18"
  family      = "postgres18"
  description = "cashflow: logical replication for Debezium CDC (6.2b), TLS only, slot WAL cap"

  # Debezium's outbox CDC (ADR-033 / ADR-038): wal_level=logical. Static: set at create.
  parameter {
    name         = "rds.logical_replication"
    value        = "1"
    apply_method = "pending-reboot"
  }
  # A stuck slot may hold at most 2 GB of WAL (10 % of the 20 GB volume), then it is
  # invalidated instead of filling the disk (the k3d cap is 768 MB on 2 GiB, ADR-038).
  parameter {
    name         = "max_slot_wal_keep_size"
    value        = "2048"
    apply_method = "immediate"
  }
  # 6.6 (ADR-042 amendment): a fixed connection ceiling instead of the class formula
  # (LEAST(DBInstanceClassMemory/9531392, 5000): ~80-110 on 1 GiB, not published exactly), so
  # the pool budget is checkable: app ~40 + Temporal 24 + Odoo 8 + Jobs 6 = 78 at peak, under
  # 100 - 5 reserved (superuser 3 + rds_superuser 2). Static: applied at create. The Free plan
  # allows only db.t4g.micro / db.t3.micro (aws.amazon.com/rds/free), so the pools are sized to
  # the class, not the class to the pools.
  parameter {
    name         = "max_connections"
    value        = "100"
    apply_method = "pending-reboot"
  }
  parameter {
    name         = "rds.force_ssl"
    value        = "1"
    apply_method = "immediate"
  }
  parameter {
    name         = "log_min_duration_statement"
    value        = "1000"
    apply_method = "immediate"
  }
  # log_connections is left at RDS's default: PostgreSQL 18 turned it from a boolean into a
  # list of aspects, and a wrong value would fail the whole parameter group (6.6 sets it
  # after reading the PG 18 family's allowed values on a live instance).
  parameter {
    name         = "log_disconnections"
    value        = "1"
    apply_method = "immediate"
  }
  # shared_preload_libraries stays RDS's default (pg_stat_statements): pgvector needs no
  # preload, and RLS / uuidv7() are core PostgreSQL 18.
}

resource "aws_cloudwatch_log_group" "pg" {
  # Created by us (not by RDS on first log line) so it has a retention, our key, and goes
  # away with `terraform destroy`.
  name              = "/aws/rds/instance/${local.name}-pg/postgresql"
  retention_in_days = var.log_retention_days
  kms_key_id        = local.data_key_arn
}

# Waived for the DEMO values only (production sets them: runbook "production values"):
#trivy:ignore:AVD-AWS-0077:exp:2027-06-30 backup retention 1 day: synthetic, re-seedable data, destroyed after each session
#trivy:ignore:AVD-AWS-0177:exp:2027-06-30 deletion protection off: the session ends with terraform destroy (danger_ variable)
resource "aws_db_instance" "pg" {
  identifier     = "${local.name}-pg"
  engine         = "postgres"
  engine_version = var.db_engine_version
  instance_class = var.db_instance_class

  db_name  = "cashflow"
  username = "cashflow_admin"
  # The master password is created, stored and rotated by RDS in Secrets Manager
  # (encrypted with our key); it is never in Terraform's state or plan.
  manage_master_user_password   = true
  master_user_secret_kms_key_id = local.data_key_arn

  allocated_storage     = var.db_allocated_storage_gb
  max_allocated_storage = var.db_max_allocated_storage_gb
  storage_type          = "gp3"
  storage_encrypted     = true
  kms_key_id            = local.data_key_arn

  db_subnet_group_name   = module.vpc.database_subnet_group_name
  vpc_security_group_ids = [aws_security_group.db.id]
  publicly_accessible    = false
  multi_az               = var.db_multi_az
  network_type           = "IPV4"

  parameter_group_name                = aws_db_parameter_group.pg.name
  iam_database_authentication_enabled = var.db_iam_auth
  ca_cert_identifier                  = "rds-ca-rsa2048-g1"

  backup_retention_period  = var.db_backup_retention_days
  backup_window            = "22:00-22:30" # UTC = 02:00 Dubai
  maintenance_window       = "fri:23:00-fri:23:30"
  copy_tags_to_snapshot    = true
  delete_automated_backups = true

  # 18.7 is pinned (the app is proven against it); minor upgrades are a reviewed change.
  auto_minor_version_upgrade  = false
  allow_major_version_upgrade = false
  apply_immediately           = true

  enabled_cloudwatch_logs_exports = ["postgresql"]
  performance_insights_enabled    = false # db.t4g.micro: keep the session cheap

  deletion_protection       = !var.danger_db_deletion_protection_off
  skip_final_snapshot       = var.danger_db_skip_final_snapshot
  final_snapshot_identifier = var.danger_db_skip_final_snapshot ? null : "${local.name}-pg-final-${replace(replace(var.expires_at, ":", ""), "T", "-")}"

  depends_on = [aws_cloudwatch_log_group.pg]
}

# ------------------------------------------------------------------ ElastiCache Valkey
# TLS in transit (required) + an AUTH token. The token is generated by Secrets Manager as
# an EPHEMERAL value and written to both the cache and the secret through write-only
# arguments: it never appears in the plan or the state. Rotation = bump the two *_version
# numbers together (runbook).
ephemeral "aws_secretsmanager_random_password" "cache_auth" {
  password_length     = 64
  exclude_punctuation = true
}

resource "aws_secretsmanager_secret" "cache_auth" {
  name                    = "${var.project}/${var.env}/cache-auth"
  description             = "Valkey AUTH token (REDIS_URL's password; External Secrets -> cashflow-app-env)"
  kms_key_id              = local.data_key_arn
  recovery_window_in_days = var.secrets_recovery_window_days
}

resource "aws_secretsmanager_secret_version" "cache_auth" {
  secret_id                = aws_secretsmanager_secret.cache_auth.id
  secret_string_wo         = ephemeral.aws_secretsmanager_random_password.cache_auth.random_password
  secret_string_wo_version = 1
}

# Our own group (a default group can't be changed later without replacing the cluster).
resource "aws_elasticache_parameter_group" "cache" {
  name        = "${local.name}-valkey8"
  family      = "valkey8"
  description = "cashflow: keys with a TTL are evicted first under memory pressure"

  parameter {
    name  = "maxmemory-policy"
    value = "volatile-lru"
  }
}

resource "aws_elasticache_replication_group" "cache" {
  replication_group_id = "${local.name}-cache"
  description          = "cashflow ${var.env}: cache, rate limits, short-term memory (BLUEPRINT 17)"

  engine               = "valkey"
  engine_version       = var.cache_engine_version
  node_type            = var.cache_node_type
  num_cache_clusters   = 1
  port                 = 6379
  parameter_group_name = aws_elasticache_parameter_group.cache.name

  subnet_group_name  = module.vpc.elasticache_subnet_group_name
  security_group_ids = [aws_security_group.cache.id]
  network_type       = "ipv4"

  at_rest_encryption_enabled = true
  kms_key_id                 = local.data_key_arn
  transit_encryption_enabled = true
  transit_encryption_mode    = "required"
  auth_token_wo              = ephemeral.aws_secretsmanager_random_password.cache_auth.random_password
  auth_token_wo_version      = aws_secretsmanager_secret_version.cache_auth.secret_string_wo_version

  automatic_failover_enabled = false # one node in demo; production: 2+ nodes, failover + multi-AZ
  multi_az_enabled           = false
  snapshot_retention_limit   = var.cache_snapshot_retention_days
  maintenance_window         = "fri:23:30-sat:00:30"
  auto_minor_version_upgrade = true
  apply_immediately          = true
}
