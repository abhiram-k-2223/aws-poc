# TicketDesk POC — Build Prompt

**How to use this file:** edit the `STACK` line in section 1 (default is Python/FastAPI), fill in the personal values, then copy everything from `## Role` to the end into your coding agent. Keep the resource prefix `tkt-<your-initials>` — the brief requires every fresher to deploy in their own prefix inside the shared pod account.

---

## Role

You are a senior full-stack and AWS platform engineer. Build the complete TicketDesk POC from scratch in the current repository: a deliberately small IT support ticket tracker plus every deployment, infrastructure, pipeline, and operations artifact needed to pass all 34 checklist items and all 5 pass/fail gates in the POC brief. The application is intentionally simple; deployment correctness, reproducibility, security, and observability are the priority. Do not use or copy `NullDesk/ticketdesk`. Do not build stretch goals. Do not mutate AWS in this session unless the user explicitly asks; build everything, run local tests/builds, and stop.

## 1. Inputs (fill these in before running)

| Input | Value |
|---|---|
| `STACK` | Python 3.12 + FastAPI + PostgreSQL *(default — Testing and Python streams)*. Alternatives: `Java 21 + Spring Boot 3 + PostgreSQL`, `.NET 8 ASP.NET Core + PostgreSQL` |
| `PREFIX` | `tkt-<your-initials>` (short, lowercase, used in every resource name) |
| `OWNER` | `<your name>` |
| `COST_CENTER` | `<cost centre / batch code>` |
| `ENVIRONMENT` | `dev` |
| `AWS_REGION` | `<e.g. ap-south-1>` |
| `ALARM_EMAIL` | `<email that will receive alarm notifications>` |
| `GITHUB_REPO` | `<github-owner>/<repo>` (push-to-main deploys only from this repo) |

If `STACK` is left blank, use the Python/FastAPI default.

## 2. Non-negotiable rules (pass/fail gates)

1. **No credentials, keys, or passwords in the repository** — no DB passwords, no AWS keys, no `.tfstate`, no real `.tfvars`, no `.env`. `.gitignore` must cover them; a secret scanner must pass.
2. **No IAM policy may contain `Action: "*"` together with `Resource: "*"`.** Use specific actions and scoped resource ARNs. (`ecr:GetAuthorizationToken` with `Resource: "*"` is the only AWS-required exception; never use a wildcard action.)
3. **The database must not be reachable from the internet.** RDS in private subnets, `publicly_accessible = false`, SG ingress only from the application security group.
4. **The whole stack must rebuild from zero using documented commands** — plain `terraform destroy` then `terraform apply` (after bootstrap) must bring back a working app, including container images and the Lambda artifact.
5. **`terraform destroy` leaves nothing billable behind** — S3 buckets `force_destroy`, ECR repos `force_delete`, RDS `skip_final_snapshot`, no leftover log groups/alarms/SNS/VPC endpoints/ENIs. Bootstrap resources (Terraform state bucket, lock table, GitHub OIDC role) live in a separate `bootstrap/` Terraform stack and are destroyed separately at final teardown; document that.
6. **All infrastructure in Terraform**, variables for anything environment-specific (prefix, owner, cost center, region, email, CIDRs, sizes), remote S3 state with DynamoDB locking, every resource tagged `Project`, `Owner`, `Environment`, `CostCenter`.
7. **Every AWS resource name is prefixed with `${var.prefix}`** because multiple freshers share the pod AWS account (S3 bucket names also include the AWS account ID). No name collisions between copies.
8. **No secrets in Terraform outputs or app logs.** Do not store the DB password in Terraform state where avoidable: use RDS-managed master password (`manage_master_user_password = true`) in Secrets Manager.

## 3. Stack rules

All stacks implement the same contract: container listens on **port 8000**, health/readiness at `GET /health`, JSON API under `/api/*`, static vanilla frontend, Python 3.12 Lambda container.

| STACK | Framework / libraries | Migrations & tests |
|---|---|---|
| **Python/FastAPI** (default) | FastAPI, uvicorn, SQLAlchemy 2, psycopg 3, Pydantic v2, boto3 | Alembic or versioned idempotent SQL runner applied at startup; pytest with TestClient and in-memory/mocked DB + mocked AWS clients |
| **Java/Spring Boot** | Java 21, Spring Boot 3 (web, jdbc/jpa, validation), AWS SDK v2 (SSM, Secrets Manager, S3 presigner) | Flyway migrations at startup; JUnit 5 |
| **.NET/ASP.NET Core** | .NET 8 Minimal API, Npgsql + EF Core (or Dapper), AWS SDK for .NET (SSM, Secrets Manager, S3 presigner) | EF Core migrations or idempotent SQL runner at startup; xUnit |

Rules for every stack:

- No authentication framework, users table, roles, or login UI. Use a fixed stub author `demo-user`.
- Tests must run without AWS credentials or a real PostgreSQL server (mock/in-memory).
- Keep the app thin: only the features below, no ORM abstractions, no repositories/services ceremony that adds no value.
- App must start and answer `/` and `/health` with HTTP 200 even when **no database is configured** (needed for M0/M1 before RDS exists). If DB config is present, `/health` checks `SELECT 1` (200 ok / 503 unhealthy); ticket endpoints return 503 JSON when DB is unconfigured.
- `GET /` on the API returns `{"service":"ticketdesk-api","status":"ok","version":"<image tag or dev>"}` so M0 can curl the load balancer root.

## 4. Required repository layout

```
app/                      # API source, migrations, unit tests (adapt dir name per stack)
frontend/                 # index.html, app.js, styles.css — no build step, vanilla JS
lambda/                   # Dockerfile, lambda_function.py, requirements.txt (Pillow)
infra/                    # Terraform: full application stack
  terraform.tfvars.example
  backend.hcl.example
bootstrap/                # Terraform: S3 state bucket, DynamoDB lock table, GitHub OIDC provider/role (local state)
  terraform.tfvars.example
scripts/
  git_sha.sh              # prints {"sha":"<full git commit sha>"} as JSON for Terraform external data
  build_push_image.sh     # builds API image (linux/amd64) and pushes <ecr_repo_url>:<git_sha>; ECR login inside
  build_push_lambda.sh    # builds Lambda image (linux/amd64) and pushes <lambda_ecr_repo_url>:<git_sha>
  smoke_test.py           # stdlib-only end-to-end smoke test (see section 10)
  load_test.js            # k6 load sanity test (see section 10)
.github/workflows/deploy.yml
Dockerfile                # multi-stage, non-root API image
docker-compose.yml        # local Postgres + API + usable frontend
Makefile
.dockerignore  .gitignore  .env.example
README.md
```

Adapt `app/` internals per stack (`src/main/java/...`, `TicketDesk.Api/`, etc.); keep all paths used in `Makefile`, workflow, and README consistent.

## 5. Application specification

### Data model (PostgreSQL 16)

- `tickets`: `id` (identity PK), `title` varchar(200) not null, `description` text not null, `category` varchar(30) not null, `priority` varchar(20) not null, `status` varchar(20) not null, `created_at` timestamptz not null, `updated_at` timestamptz not null. Indexes on `status`, `priority`, `category`.
- `comments`: `id` identity PK, `ticket_id` FK → tickets `ON DELETE CASCADE`, `body` text not null, `author` varchar(100) not null default `demo-user`, `created_at` timestamptz not null.
- `attachments`: `id` identity PK, `ticket_id` FK **unique** → tickets `ON DELETE CASCADE` (max one attachment per ticket), `s3_key` text not null, `thumbnail_key` text, `filename` varchar(255) not null, `content_type` varchar(100) not null, `created_at` timestamptz not null.

Enumerated values (exact uppercase strings in API and DB CHECK constraints):

- Status: `OPEN`, `IN_PROGRESS`, `RESOLVED`, `CLOSED`; new tickets are `OPEN`.
- Priority: `LOW`, `MEDIUM`, `HIGH`, `URGENT`.
- Category: `HARDWARE`, `SOFTWARE`, `NETWORK`, `ACCESS`, `OTHER`.

### Endpoints

| Method & path | Behaviour |
|---|---|
| `GET /` | Service info JSON (see stack rules) |
| `GET /health` | Liveness/DB check as described in stack rules |
| `POST /api/tickets` | Body `{title, description, category, priority}` → 201 ticket. Validate required, lengths, enum values; 400 on invalid |
| `GET /api/tickets?status=&priority=&category=` | All filters optional, combined with AND; newest first; each value validated if present; returns JSON array of tickets |
| `GET /api/tickets/{id}` | Ticket plus `comments` (chronological, oldest first) and `attachment` (object or null). Attachment includes `filename`, `content_type`, `download_url` (presigned S3 GET, 300s), `thumbnail_url` (presigned GET only if thumbnail object exists via S3 HeadObject, else null) |
| `PATCH /api/tickets/{id}/status` | Body `{status}`. Enforce forward-only flow `OPEN → IN_PROGRESS → RESOLVED → CLOSED` (no skipping, no going back); 409 on invalid transition; 400 on unknown status; update `updated_at`. Return updated ticket |
| `GET /api/tickets/{id}/comments` | Chronological comments array |
| `POST /api/tickets/{id}/comments` | Body `{body}` non-empty ≤ 2000 chars; author fixed `demo-user`; 201 comment |
| `POST /api/tickets/{id}/attachment/presign` | Body `{filename, content_type}`. Validate ticket exists and `content_type` in `image/png`, `image/jpeg`, `image/gif`, `image/webp`, `application/pdf`. Sanitise filename (basename, strip non `[A-Za-z0-9._-]`). Generate attachment UUID. Key: `attachments/{ticket_id}/{attachment_uuid}/{filename}`; thumbnail key (images only): `thumbnails/{ticket_id}/{attachment_uuid}.jpg`. Upsert attachment row for the ticket (replace previous row and delete old S3 objects best-effort if replacing). Return `{upload_url, method:"PUT", headers:{"Content-Type": content_type}, key}` with a 300s presigned S3 PUT URL. **The API never receives or proxies file bytes.** |
| `GET /api/dashboard/counts` | `{by_status:{OPEN:n,IN_PROGRESS:n,RESOLVED:n,CLOSED:n}, by_priority:{LOW:n,MEDIUM:n,HIGH:n,URGENT:n}}` — always include all keys including zeros |

Error responses are JSON `{"detail": "..."}` (or equivalent); map missing ticket → 404, invalid transition → 409, unconfigured DB → 503. No delete endpoints required.

### Runtime configuration

- On startup, if env `APP_CONFIG_PREFIX` is set (ECS sets it to `/${prefix}/config`): fetch configuration at runtime with the **ECS task role** via SSM Parameter Store `GetParametersByPath(Path=APP_CONFIG_PREFIX)`. Parameters: `db_host`, `db_port`, `db_name`, `db_secret_arn`, `s3_attachments_bucket`, `aws_region`. Then fetch the RDS-managed Secrets Manager secret JSON at `db_secret_arn` (`username`, `password`) with the same task role. Build the PostgreSQL connection string at runtime (use `sslmode=require`). Retry SSM/Secrets/RDS connect with backoff (up to ~120s) because RDS may still be initialising; then run migrations idempotently and serve.
- If `APP_CONFIG_PREFIX` is unset (local dev/M0/M1): read standard env vars `DATABASE_URL` (or `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`), `S3_ATTACHMENTS_BUCKET`, `AWS_REGION`. If no DB config, start in no-DB mode (root and `/health` work; ticket endpoints 503).
- Use AWS SDK default credential chain (task role on ECS, env/CLI locally). Never log the DB password or full presigned URLs with credentials.
- App startup/entrypoint must also work with `docker run -p 8000:8000 <image>` expecting no arguments and no mounted files.

### Migrations

Versioned, idempotent schema migration under `app/` that runs automatically on startup/deploy when DB is configured. It must create all tables/indexes/constraints from empty and be safe to run repeatedly.

## 6. Frontend specification

Static vanilla HTML/CSS/JS (`frontend/index.html`, `app.js`, `styles.css`), no CDN dependency, no build step, responsive enough for demo. Uses relative `/api/...` and `/health` URLs so it works unchanged behind CloudFront and in local dev. Single-page layout with:

- Header "TicketDesk" and stub user `demo-user`.
- Dashboard tiles: counts by status and priority, refresh after mutations.
- Create-ticket form: title, description, category dropdown, priority dropdown, submit; show validation errors.
- Filter bar: status, priority, category (with "All" option) — refetches list.
- Ticket list/table: title, category, priority, status, created; selectable rows.
- Ticket detail panel: description, status action buttons (only valid next status, or disabled when CLOSED), comments timeline + add-comment form, attachment section:
  - If none: file input + Upload button (accept images + PDF; client-side 10 MB limit).
  - If present: image thumbnail (when `thumbnail_url` available) or file icon for PDF, filename, download link, option to replace with a new upload.
  - Upload flow: call presign endpoint → `fetch(upload_url, {method:"PUT", headers: presign.headers, body: file})` directly to S3 → refresh ticket. For images, poll `GET /api/tickets/{id}` every 2s up to 30s until `thumbnail_url` is non-null, then show thumbnail.
- Loading, empty, and error states for every API call; no unhandled promise errors; basic accessible labels/alt text.

Local dev: `docker-compose.yml` brings up PostgreSQL + API (with migrations) and makes the full frontend usable at `http://localhost:8000` (e.g. API serves `frontend/` when `SERVE_STATIC=true`, default false in production). A `.env.example` documents local env vars. Local attachment upload may use real AWS credentials/bucket env vars; basic CRUD must work without AWS.

## 7. AWS architecture (Terraform `infra/`)

Provider `default_tags`: `Project = "TicketDesk"`, `Owner = var.owner`, `Environment = var.environment`, `CostCenter = var.cost_center`. Every taggable resource inherits these. All resource names start with `var.prefix`; short names where AWS limits apply (ALB name ≤ 32 chars).

### Networking

- VPC (`cidr` var, default `10.20.0.0/16`), DNS support + hostnames enabled, 2 AZs from `data.aws_availability_zones.available`.
- 2 public subnets + 2 private subnets, one of each per AZ, with route tables and IGW for public subnets only.
- **No NAT gateway.** Use a free S3 gateway VPC endpoint (attached to private route tables) plus interface VPC endpoints in both private subnets (same SG) for: `ecr.api`, `ecr.dkr`, `logs`, `secretsmanager`, `ssm`. This keeps "only the load balancer sits in a public subnet" literally true; note interface endpoints in README/cost notes.
- Security groups chained by reference, never `0.0.0.0/0` except the public ALB inbound listener:
  - `alb-sg`: inbound TCP 80 from `0.0.0.0/0` (public entry point); egress TCP 8000 to `app-sg`.
  - `app-sg`: inbound TCP 8000 from `alb-sg`; egress TCP 5432 to `rds-sg`, TCP 443 to `vpce-sg`.
  - `rds-sg`: inbound TCP 5432 from `app-sg`; no egress.
  - `vpce-sg`: inbound TCP 443 from `app-sg`; no egress.

### Container registry and images

- ECR repository `${prefix}-api`: `image_scanning_configuration { scan_on_push = true }`, `image_tag_mutability = "MUTABLE"`.
- ECR repository `${prefix}-lambda`: `scan_on_push = true`, `force_delete = true`.
- API image tag = full git commit SHA from `scripts/git_sha.sh` (resolve in Terraform with `external` data source; allow `var.image_tag` override). Never `latest`.
- Images built/pushed by Terraform `null_resource` + `local-exec` calling `scripts/build_push_image.sh` / `scripts/build_push_lambda.sh` so that a fresh `terraform apply` after `terraform destroy` works. Triggers include git SHA + hashes of source/Dockerfile. Scripts do `aws ecr get-login-password | docker login` themselves and build `--platform linux/amd64`. `null_resource` destroy is a no-op; ECR repos are `force_delete = true`.
- ECR repo URLs are derived from `aws_ecr_repository.*.repository_url`.

### ECS Fargate + ALB

- ALB (`aws_lb`, internet-facing, 2 public subnets, `alb-sg`), HTTP listener port 80 forwarding to target group.
- Target group: `target_type = "ip"`, port 8000, protocol HTTP, VPC, health check `GET /health` (matcher 200, interval 15s, timeout 5s, healthy 2, unhealthy 3), deregistration delay 30s.
- ECS cluster `${prefix}-cluster` (no Container Insights to control cost).
- Task definition family `${prefix}-api`, Fargate, `network_mode = "awsvpc"`, `runtime_platform { operating_system_family = "LINUX", cpu_architecture = "X86_64" }`, container name **`api`**, port 8000, cpu/memory variables (defaults sized for the stack: Python 256/512, Java/.NET 512/1024), logConfiguration `awslogs` → log group `/ecs/${prefix}-api` (stream prefix `ecs`), env `APP_CONFIG_PREFIX=/${prefix}/config`, `AWS_REGION=var.aws_region`, `SERVE_STATIC=false`.
- Task execution role: ECR pull on the API repo (`ecr:GetAuthorizationToken` resource `*`; `ecr:BatchGetImage`, `ecr:BatchCheckLayerAvailability`, `ecr:GetDownloadUrlForLayer` on repo ARN) + `logs:CreateLogStream`, `logs:PutLogEvents` on the API log group ARN (`:log-stream:*`). No other permissions.
- Task role: `ssm:GetParametersByPath` on the config parameter path ARN(s), `secretsmanager:GetSecretValue` on the exact RDS secret ARN, `s3:GetObject`/`s3:PutObject`/`s3:DeleteObject` on `${attachments_bucket_arn}/attachments/*`, `s3:GetObject` on `${attachments_bucket_arn}/thumbnails/*`. No other permissions.
- ECS service `api` (or `${prefix}-api` — use variable output consistently), `launch_type = "FARGATE"`, private subnets only, `assign_public_ip = false`, `app-sg`, desired count variable default 1 (allow 2), `deployment_circuit_breaker { enable = true, rollback = true }`, `wait_for_steady_state = true`, `depends_on = [aws_db_instance.main, ...config params, image push]`. Register target group attachment via `load_balancer` block; target_group_arn output.
- App health/startup is tied to `/health`; ALB only reaches tasks in private subnets.

### RDS + secrets + Parameter Store

- `aws_db_instance` PostgreSQL (`engine = "postgres"`, version variable default `"16"`), instance class variable default `"db.t4g.micro"`, allocated storage 20 GB gp3, `storage_encrypted = true`, `publicly_accessible = false`, private DB subnet group spanning both private subnets, `rds-sg`, `backup_retention_period = 7`, `deletion_protection = false`, `skip_final_snapshot = true`, `apply_immediately = true`, `auto_minor_version_upgrade = true`, `manage_master_user_password = true`, `username = "ticketdesk"`, `db_name = "ticketdesk"`, `multi_az` variable default false. No password anywhere in Terraform code/vars. The RDS-managed secret ARN comes from `aws_db_instance.main.master_user_secret[0].secret_arn`.
- SSM String parameters under `/${prefix}/config/`: `db_host` (RDS address), `db_port` (5432), `db_name`, `db_secret_arn`, `s3_attachments_bucket`, `aws_region`. Standard tier; no secrets here.
- RDS creation takes minutes; ECS service must depend on the RDS instance being available. Startup retry covers migration timing.

### S3 + CloudFront frontend

- Frontend bucket `${prefix}-frontend-${account_id}`: `force_destroy = true`, SSE-S3 default encryption, all four public access blocks true, `BucketOwnerEnforced` ownership. Upload every file under `frontend/` with `aws_s3_object` using `for_each = fileset(...)`, `source`, `etag = filemd5(...)`, `content_type` map (html/css/js/svg/png/ico/json). No direct public access.
- CloudFront distribution:
  - Origin 1: S3 frontend bucket via **Origin Access Control** (SigV4, always sign); bucket policy allows `cloudfront.amazonaws.com` `s3:GetObject` on bucket objects only when `AWS:SourceArn` equals this distribution's ARN.
  - Origin 2: custom origin = ALB DNS name, HTTP-only, port 80, read timeout 30s.
  - `default_root_object = "index.html"`, viewer protocol `redirect-to-https`, IPv6 enabled.
  - Default behavior `*` → S3 origin, CachingDisabled policy (or a 0-TTL custom policy) so `terraform apply` changes are immediately visible.
  - Ordered behavior `/api/*` → ALB origin, allowed methods GET/HEAD/OPTIONS/PUT/POST/PATCH/DELETE, cached methods GET/HEAD, cache policy **CachingDisabled** (managed ID `4135ea2d-6df8-44a3-9df3-4b84bd3f479c`), origin request policy **AllViewerExceptHostHeader** (managed ID `b689b0a8-53d0-40ab-baf2-68738e2966ac`).
  - Ordered behavior `/health` → ALB origin, GET/HEAD only, CachingDisabled, AllViewerExceptHostHeader.
  - Output `cloudfront_url = "https://${domain_name}"`; `alb_url = "http://${alb.dns_name}"`.

### S3 attachments + network + CORS

- Bucket `${prefix}-attachments-${account_id}`: `force_destroy = true`, SSE-S3 default encryption, all public access blocks true, `BucketOwnerEnforced`, no versioning.
- CORS for browser presigned PUT: allowed origins `["*"]` (bucket is private; only valid presigned URLs work), methods `["GET","HEAD","PUT"]`, allowed headers `["*"]`, expose headers `["ETag"]`, max age 3000.
- S3 bucket notification for `s3:ObjectCreated:*` on prefix `attachments/` → Lambda function; add `aws_lambda_permission` with `source_arn = bucket ARN`, `principal = "s3.amazonaws.com"`.

### Lambda thumbnail generator (container image)

- `lambda/Dockerfile` from `public.ecr.aws/lambda/python:3.12` with `requirements.txt` (Pillow), `lambda_function.py`, `CMD ["lambda_function.handler"]`.
- Function `${prefix}-thumbnail`, `package_type = "Image"`, `image_uri = "${lambda_ecr_repo_url}:${git_sha}"`, memory 512 MB, timeout 30s, architecture x86_64, NOT in VPC, log group `/aws/lambda/${prefix}-thumbnail` retention 7 days.
- Lambda execution role: logs `CreateLogStream`/`PutLogEvents` on its log group; `s3:GetObject` on attachments bucket `attachments/*`; `s3:PutObject` on attachments bucket `thumbnails/*`. Nothing else.
- Handler behaviour: read `Records[0].s3.bucket.name` and URL-decoded `object.key`; ignore keys not under `attachments/` or ending `/`. Parse key `attachments/{ticket_id}/{attachment_uuid}/{filename}` → output key `thumbnails/{ticket_id}/{attachment_uuid}.jpg`. Download to `/tmp`, open with Pillow + `ImageOps.exif_transpose`, handle RGBA/palette over white background, convert RGB, `thumbnail((320, 320))`, save JPEG quality 85, upload with `ContentType=image/jpeg`. For non-image/PDF (or unsupported image) log and return `{"skipped": true}` without failing; catch/log errors cleanly. No DB access from Lambda; API computes the deterministic thumbnail key and checks existence with HeadObject. Prefix guard prevents recursion.

### Bootstrap stack (`bootstrap/`, local Terraform state)

Separate Terraform root, local state (gitignored), creates:

- S3 state bucket `${prefix}-tfstate-${account_id}` (versioning enabled, SSE-S3, public access blocked, `force_destroy = true`) and DynamoDB lock table `${prefix}-tflock` (hash key `LockID`, PAY_PER_REQUEST).
- GitHub Actions OIDC provider: optional input `existing_oidc_provider_arn`; if empty, create provider for `token.actions.githubusercontent.com` (client ID `sts.amazonaws.com`); if provided, reuse it (shared AWS account may already have one — README documents how to find it).
- GitHub deploy IAM role `${prefix}-github-deploy`: trust only `repo:${var.github_repo}:ref:refs/heads/main` via `token.actions.githubusercontent.com:sub` (aud `sts.amazonaws.com`). Permissions scoped to this prefix's resources:
  - `ecr:GetAuthorizationToken` (resource `*`), ECR push/pull actions on the API repository ARN only.
  - `ecs:DescribeTaskDefinition`, `ecs:RegisterTaskDefinition` (task definition family ARN `${prefix}-api*`), `ecs:UpdateService`, `ecs:DescribeServices` on the ECS service, `iam:PassRole` on the task execution role and task role ARNs with `iam:PassedToService = ecs-tasks.amazonaws.com`. No wildcard actions/resources, no admin policy.
- Outputs: `state_bucket_name`, `lock_table_name`, `github_deploy_role_arn`, `oidc_provider_arn`.

### Terraform outputs (`infra/`)

Output at minimum: `alb_url`, `cloudfront_url`, `ecr_repository_name`, `ecr_repository_url`, `lambda_ecr_repository_url`, `lambda_function_name`, `ecs_cluster_name`, `ecs_service_name`, `ecs_task_definition_family`, `ecs_container_name` (value `api`), `target_group_arn`, `rds_address`, `attachments_bucket_name`, `frontend_bucket_name`, `cloudfront_distribution_id`, `dashboard_name`, `alarm_topic_arn`, `config_param_prefix`.

## 8. CI/CD (`.github/workflows/deploy.yml`)

On `push` to `main` and `workflow_dispatch`; `permissions: { id-token: write, contents: read }`; single job (or ordered jobs with `needs`) so any failure blocks later steps and nothing deploys. Concurrency group cancels/queues overlapping deploys. Steps:

1. `actions/checkout` with `fetch-depth: 0`.
2. Set up the stack runtime; run unit tests.
3. Secret scan with gitleaks (`gitleaks detect --source . --redact --verbose` or pinned gitleaks action) — fails the job on findings.
4. Configure AWS credentials with OIDC: role from secret `AWS_ROLE_ARN`, region from var `AWS_REGION` (no static AWS keys).
5. Login to ECR; build API image `--platform linux/amd64` tagged with `${GITHUB_SHA}`; push to ECR repository from var `ECR_REPOSITORY`.
6. Deploy to ECS without Terraform: read current task definition from family var `TASK_DEFINITION_FAMILY`, replace `.containerDefinitions[] | select(.name == env.CONTAINER_NAME) | .image` with `${ECR_REGISTRY}/${ECR_REPOSITORY}:${GITHUB_SHA}` using `jq` (strip read-only fields: `taskDefinitionArn`, `revision`, `status`, `requiresAttributes`, `compatibilities`, `registeredAt`, `registeredBy`, `deregisteredAt`), `aws ecs register-task-definition`, `aws ecs update-service --cluster "$ECS_CLUSTER" --service "$ECS_SERVICE" --task-definition "$NEW_ARN" --force-new-deployment`, then `aws ecs wait services-stable --cluster ... --services ...`.
7. Smoke test: `python3 scripts/smoke_test.py "$APP_URL"` — fails the job on any error (which is after deployment, per the brief's order; earlier failing test/secret-scan blocks steps 4–7 entirely).
8. Trigger via `workflow_dispatch` allowed too; on failure, the pipeline exits nonzero and does not run remaining steps.

Required GitHub repository configuration (document exact names in README; do not commit values):

- Secrets: `AWS_ROLE_ARN`
- Variables: `AWS_REGION`, `ECR_REPOSITORY`, `ECS_CLUSTER`, `ECS_SERVICE`, `TASK_DEFINITION_FAMILY`, `CONTAINER_NAME` (`api`), `APP_URL` (CloudFront URL).

Note: pipeline only redeploys the API container image. Frontend, Lambda, and infrastructure changes are applied with `terraform apply` (documented; bootstrap role does not need plan/apply rights).

## 9. Observability (Terraform)

- CloudWatch log groups with finite retention (variable `log_retention_days` default 7): `/ecs/${prefix}-api` and `/aws/lambda/${prefix}-thumbnail`; both tagged.
- SNS topic `${prefix}-alarms` with email subscription to `var.alarm_email` (user must confirm the email). Output `alarm_topic_arn`.
- Dashboard `${prefix}-dashboard` (`aws_cloudwatch_dashboard`) with widgets covering:
  - ALB request count (`RequestCount`) and error rate (5xx / requests, using target and ELB 5xx metrics) for the ALB `LoadBalancer` dimension;
  - ALB response time (`TargetResponseTime` average);
  - ECS service CPU and memory (`AWS/ECS` `CPUUtilization`, `MemoryUtilization`, dimensions `ClusterName`, `ServiceName`);
  - RDS CPU (`CPUUtilization`) and connections (`DatabaseConnections`, dimension `DBInstanceIdentifier`).
- Three alarms, each with `alarm_actions = [sns_topic_arn]` and `ok_actions = [sns_topic_arn]`, `treat_missing_data = "notBreaching"`:
  1. `${prefix}-alb-5xx`: ALB 5xx count (use valid ALB dimensions/metrics; e.g. target 5xx sum ≥ 1 over 1 minute, or metric math summing ELB+target 5xx).
  2. `${prefix}-unhealthy-targets`: `UnHealthyHostCount` max ≥ 1 over 1 minute (dimensions `LoadBalancer`, `TargetGroup`).
  3. `${prefix}-rds-cpu`: RDS `CPUUtilization` average > 75% for 5 minutes (1-minute periods, 5 datapoints).

## 10. Scripts, tests, local dev

- **`scripts/git_sha.sh`**: prints `{"sha":"$(git rev-parse HEAD)"}`.
- **`scripts/build_push_image.sh <ecr_repo_url> <tag> <region>`**: `aws ecr get-login-password --region "$3" | docker login --username AWS --password-stdin "${1%%/*}"`; `docker build --platform linux/amd64 -t "$1:$2" .`; `docker push "$1:$2"`. `set -euo pipefail`. Same pattern for `build_push_lambda.sh` building `lambda/`.
- **Dockerfile**: multi-stage; final stage has only runtime (Python slim + venv / JRE / ASP.NET runtime), no compilers/SDKs/build tools; non-root user (`USER appuser` / numeric UID); workdir app; EXPOSE 8000; CMD starts server on 8000. `.dockerignore` excludes `.git`, tests if appropriate, `infra`, `bootstrap`, `frontend` unless `SERVE_STATIC` needs it, tfstate, docs.
- **`.github` gitleaks clean**: no real or realistic secrets in examples or history. `.env.example` uses placeholders like `change-me`.
- **Unit tests**: cover ticket creation/validation, list filtering, status transition rules (valid chain + invalid skip/back 409), comments, dashboard counts all keys, presign validation/metadata + mocked S3 presign, `/health` with and without DB config. Must pass without network/AWS.
- **`scripts/smoke_test.py`** (stdlib only, arg or `BASE_URL` env):
  1. `GET /health` → 200; `GET /` → 200.
  2. `POST /api/tickets` with unique `[smoke]` title → 201 id.
  3. `GET /api/tickets?status=OPEN&priority=HIGH&category=SOFTWARE` contains id.
  4. `PATCH` status `IN_PROGRESS`, `RESOLVED`, `CLOSED`; assert an invalid transition (e.g. OPEN→RESOLVED on a second ticket) returns 409 (optional basic check).
  5. `POST /api/tickets/{id}/comments` and `GET /api/tickets/{id}` includes comment.
  6. `GET /api/dashboard/counts` has all status/priority keys and CLOSED count ≥ 1.
  7. Attachment end-to-end: presign with a tiny valid PNG (embedded base64, content_type `image/png`), `PUT` bytes to `upload_url` with returned headers, poll `GET /api/tickets/{id}` up to 60s until `attachment.thumbnail_url` is present, `GET` the thumbnail URL expecting 200 and JPEG bytes, `GET` download_url expecting 200. This verifies S3 presigned upload + Lambda thumbnail from the pipeline.
  8. Print concise pass/fail summary; nonzero exit on failure.
- **`scripts/load_test.js`** (k6): `BASE_URL` env; 20 VUs for 5 minutes (ramp 30s, hold 5m, ramp down 30s); mix of read calls (`/health`, `/api/tickets`, `/api/dashboard/counts`) and periodic ticket creation (e.g. every 10th iteration); no attachment uploads; threshold `http_req_failed: ['rate<0.01']`, print summary; goal is zero errors.
- **`docker-compose.yml`**: local Postgres 16 + API (build `.`), healthcheck, migrations, frontend accessible at `http://localhost:8000`.
- **`Makefile`** targets: `test`, `local-up`, `local-down`, `bootstrap`, `init`, `plan`, `apply`, `destroy`, `rebuild`, `smoke`, `load-test`. `init` wires the S3 backend using `bootstrap` outputs (or `infra/backend.hcl` if present); `smoke`/`load-test` read `cloudfront_url` output unless `BASE_URL` is set; `rebuild` = destroy + apply. Keep recipes simple and detectable so they fail loudly.

## 11. README requirements

A new joiner must be able to deploy from zero using only the README:

- Purpose, architecture diagram (ASCII or mermaid), AWS services used, repo layout.
- Prerequisites: Docker, Terraform >= 1.6, AWS CLI v2, git, make, Python 3.12 (for smoke script), k6 (load test), GitHub CLI optional; note Docker must be running for `terraform apply` (Terraform builds/pushes images).
- Exact from-zero steps: push repo to GitHub, configure bootstrap tfvars, `make bootstrap`, copy `infra` vars/backend, `make init`, `make plan`, `make apply`, confirm SNS email, get outputs, optional GitHub Actions OIDC setup (variables/secrets table), push to main.
- Local development: `make test`, `make local-up`, URLs.
- Runtime config/secrets flow (SSM → task role, RDS secret → task role) and why no password is in the repo.
- API endpoint summary and app feature list.
- Operations: dashboard/alarm names, log group names, smoke test, load test, alarm email confirmation.
- Teardown: `make destroy`, what bootstrap resources remain, how to destroy bootstrap for zero billable resources; note RDS deletion time, S3/ECR force cleanup, state bucket warning.
- Troubleshooting basics: ECS stopped task reason + CloudWatch logs, unhealthy targets, CloudFront 403/502, presigned PUT 403 (CORS/content-type), Lambda thumbnail logs.
- Explicit note of intentionally deferred items (stretch goals only): HTTPS custom domain/ACM, autoscaling, Cognito, blue/green, scheduler, DynamoDB.
- Cost notes: RDS, ALB, Fargate, interface VPC endpoints are the main charges; no NAT gateway.

## 12. Out of scope — do not build

Authentication/login/Cognito, user/role tables, multiple projects/tags/search/email/push notifications/localization/admin UI, nested comment threads (flat chronological comments only), pagination, multiple attachments per ticket, attachment delete endpoint, HTTPS/custom domain/ACM, ECS autoscaling, blue/green deployments, scheduled shutdown, DynamoDB, NAT gateway, S3 versioning, custom KMS keys, WAF, multi-AZ RDS (variable allowed, default off), CI/CD for frontend/Lambda/infra, Terraform apply in GitHub Actions.

## 13. Definition of done — all 34 checklist items

Container: (1) multi-stage Dockerfile; (2) non-root user; (3) no SDK/compiler/build tools in final image; (4) image tagged with git commit SHA, not latest; (5) ECR scan on push enabled.
IaC: (6) all infra in Terraform, nothing by hand; (7) remote state with locking; (8) no hardcoded env-specific values — variables; (9) `terraform destroy` then `terraform apply` rebuilds whole stack successfully.
Network/compute: (10) app container in private subnets; (11) only ALB in public subnets; (12) security groups reference SGs, not `0.0.0.0/0` (except public ALB ingress); (13) health check configured, target group healthy; (14) at least two AZs; (15) app reachable through ALB URL.
Database/config: (16) RDS private subnet, `publicly_accessible = false`; (17) DB password in Secrets Manager; (18) app config in Parameter Store read at runtime; (19) no credentials in repo, scan passes; (20) encryption at rest on DB and buckets; (21) automated backups with non-zero retention.
Frontend/serverless: (22) frontend via CloudFront, S3 bucket not public; (23) attachments via presigned URL, not through API; (24) Lambda triggered by S3 upload, works end to end.
Pipeline: (25) push to main deploys automatically, no manual AWS steps; (26) failing test or secret scan blocks deploy; (27) smoke test runs post-deploy.
Operations: (28) CloudWatch logs with finite retention; (29) dashboard with requests, errors, latency, CPU/memory (+ DB connections); (30) three working alarms wired to SNS.
Housekeeping: (31) every resource tagged Project, Owner, Environment, CostCenter; (32) IAM task role scoped, no `*` on `*`; (33) spend report possible from tags, README cost notes; (34) README a new joiner can deploy from.

## 14. Working rules for this session

- Read this whole prompt, then build in this order: app + tests → frontend → Dockerfile + compose → Lambda → Terraform base/network → ECS/RDS/secrets/S3/CloudFront/Lambda wiring → bootstrap → scripts/Makefile → workflow → README.
- Run unit tests for the chosen stack, `docker build` for API and Lambda if Docker is available, `terraform fmt -check` and `terraform validate` (`terraform init -backend=false` where needed). Do not `terraform apply`, push images, or create cloud resources unless explicitly asked.
- If a stack-specific detail is ambiguous, choose the simplest option that satisfies this spec; record any decisions in README. Do not add features from section 12.
- Leave the repo ready to commit (initialize git if needed; include `.gitignore`), but do not commit personal tfvars, state, build artifacts, or secrets.
