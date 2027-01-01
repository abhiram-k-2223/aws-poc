# TicketDesk — AWS POC

A deliberately small IT support ticket tracker plus the full AWS deployment,
CI/CD, and operations stack around it. The app is intentionally simple; the
point of the POC is a reproducible, secure, observable deployment.

- **Stack:** Python 3.12, FastAPI, SQLAlchemy 2, psycopg 3, PostgreSQL 16
- **Frontend:** vanilla HTML/CSS/JS, no build step
- **Infrastructure:** Terraform (remote S3 state + DynamoDB locking)
- **Deploy target:** ECS Fargate (private subnets) behind an ALB, frontend on
  S3 + CloudFront, attachment processing on S3 event → Lambda container
- **CI/CD:** GitHub Actions with OIDC (no static AWS keys)
- **Everything is prefixed with `var.prefix`** so several people can share one
  AWS account without name collisions.

---

## Architecture

```text
Browser
  │
  ├── HTTPS ──> CloudFront distribution
  │               ├── /* (default) ──OAC──> S3 frontend bucket (private)
  │               ├── /api/*  ──HTTP:80──> ALB (public subnets, 2 AZs)
  │               └── /health ──HTTP:80──> ALB
  │                                           │ :8000
  │                                           ▼
  │                              ECS Fargate service "api" (private subnets, no public IP)
  │                                ├──> RDS PostgreSQL 16 (private, encrypted, 7-day backups)
  │                                ├──> SSM Parameter Store  /<prefix>/config/*
  │                                ├──> Secrets Manager     RDS-managed master secret
  │                                └──> S3 attachments bucket (private, SSE-S3)
  │
  ├── Presigned PUT upload ──────────────> S3 attachments bucket   (file never goes through the API)
  └── Presigned GET download/thumbnail ──> S3 attachments bucket

S3 ObjectCreated (attachments/) ──> Lambda "thumbnail" (container image, Pillow)
                                      └──> S3 thumbnails/<ticket>/<uuid>.jpg

ECR (api + lambda images) <── built/pushed by Terraform local-exec (and by CI for the API)
CloudWatch Logs + Dashboard + 3 Alarms ──> SNS topic ──> email
No NAT gateway: S3 gateway endpoint + interface endpoints for ecr.api, ecr.dkr, logs, secretsmanager, ssm
```

### AWS services used

VPC, subnets, security groups, VPC endpoints (S3 gateway + 5 interface
endpoints), Application Load Balancer, ECS Fargate, ECR, RDS PostgreSQL,
Secrets Manager, SSM Parameter Store, S3 (frontend, attachments, Terraform
state), CloudFront, Lambda, CloudWatch (Logs, Dashboard, Alarms), SNS,
IAM (roles + GitHub OIDC provider), DynamoDB (Terraform lock table), and STS
via GitHub OIDC.

### Repository layout

```text
app/                      FastAPI API, SQL migration, unit tests
  main.py                 routes, validation, S3 presigning, runtime lifespan
  config.py               env mode + SSM/Secrets Manager runtime mode
  db.py                   engine, startup retry, versioned idempotent SQL runner
  models.py  schemas.py   SQLAlchemy models, Pydantic schemas/enums
  migrations/001_init.sql PostgreSQL schema
  tests/                  pytest suite (SQLite in-memory + mocked AWS)
frontend/                 index.html, app.js, styles.css (no build step)
lambda/                   Lambda thumbnail Dockerfile, lambda_function.py, tests
infra/                    Terraform application stack (+ tfvars/backend examples)
bootstrap/                Terraform S3 state bucket, lock table, GitHub OIDC role
scripts/
  git_sha.sh              prints {"sha":"<git HEAD sha>"} for Terraform external data
  build_push_image.sh     builds/pushes API image <ecr_repo>:<git_sha>
  build_push_lambda.sh    builds/pushes Lambda image <ecr_repo>:<git_sha>
  smoke_test.py           stdlib-only end-to-end smoke test
  load_test.js            k6 load sanity test
.github/workflows/deploy.yml
Dockerfile                multi-stage, non-root API image
docker-compose.yml        local Postgres 16 + API + frontend
Makefile
.env.example  .dockerignore  .gitignore
```

`BUILD_PROMPT.md` and `AFTER_DEVELOPMENT_STEPS.md` are the planning/runbook
documents for this POC; this README is the deploy-from-zero guide.

---

## Prerequisites

- **Docker or Podman** (running; Podman is auto-detected by the image build
  scripts, or set `CONTAINER_ENGINE=docker|podman`; on Apple Silicon enable
  amd64 emulation). Terraform's `local-exec` builds and pushes both images, so
  the container engine **must be running during `terraform apply`**. Local dev
  uses `docker compose` or `podman-compose` automatically.
- **Terraform >= 1.6**
- **AWS CLI v2**, configured (`aws sts get-caller-identity`) with permissions
  to create the resources above in the shared pod account.
- **git**, **make**
- **Python 3.12** (local development/tests; `scripts/smoke_test.py` is
  stdlib-only so any Python 3.9+ can run it)
- Optional: **k6** for `make load-test`, **GitHub CLI (`gh`)** for repository
  configuration, **jq** (already on GitHub runners).

The default region in the examples is `ap-south-1`; use any region with at
least two AZs and `db.t4g.micro` + PostgreSQL 16 available.

---

## Deploy from zero

Replace every placeholder value before running. `prefix` must be unique in the
shared AWS account (e.g. `tkt-ab` for initials AB); keep it short (the ALB and
target group names are truncated to 32 characters). The same `prefix`, `owner`,
`cost_center`, `environment`, and `aws_region` go into both tfvars files.

### 0. Commit and push the repository

Terraform tags images with the **full git commit SHA** (`scripts/git_sha.sh`),
so the repository must be a git repo with at least one commit *before*
`make plan`/`make apply`.

```bash
git init -b main
git add .
git commit -m "Initial TicketDesk POC"
git remote add origin git@github.com:<you>/<repo>.git
git push -u origin main
```

The first push starts `.github/workflows/deploy.yml`; it will fail at the AWS
OIDC step until step 6 is done. That is expected.

### 1. Bootstrap: remote state, lock table, GitHub OIDC role

```bash
cp bootstrap/terraform.tfvars.example bootstrap/terraform.tfvars
# edit bootstrap/terraform.tfvars: prefix, owner, cost_center, environment,
# aws_region, github_repo = "<github-owner>/<repo>"
make bootstrap
```

If the shared AWS account already has a GitHub OIDC provider, set
`existing_oidc_provider_arn` in `bootstrap/terraform.tfvars` to reuse it
instead of creating another one. Find it with:

```bash
aws iam list-open-id-connect-providers
aws iam get-open-id-connect-provider --open-id-connect-provider-arn <arn>
```

Bootstrap uses local Terraform state (`bootstrap/terraform.tfstate`, gitignored)
and creates:

- S3 state bucket `<prefix>-tfstate-<account-id>` (versioned, SSE-S3, private, `force_destroy = true`)
- DynamoDB lock table `<prefix>-tflock` (`LockID`, PAY_PER_REQUEST)
- GitHub OIDC provider (unless reused) and deploy role `<prefix>-github-deploy`

Show the outputs (needed in step 6):

```bash
terraform -chdir=bootstrap output
```

### 2. Configure and apply the application stack

```bash
cp infra/terraform.tfvars.example infra/terraform.tfvars
# edit infra/terraform.tfvars: prefix, owner, cost_center, environment,
# aws_region, alarm_email (prefix/owner/cost_center/region must match bootstrap)
```

Initialize the S3 backend. `make init` reads the bucket and lock-table names
from the bootstrap outputs and the region from `infra/terraform.tfvars`:

```bash
make init
```

Alternatively, `cp infra/backend.hcl.example infra/backend.hcl`, fill it from
the bootstrap outputs, and `make init` will use `infra/backend.hcl`.

```bash
make plan
make apply
```

`make apply` prompts for confirmation. Expect roughly 10–20 minutes on the
first run, mostly waiting for RDS. During apply Terraform:

1. creates the network, ECR repos, ALB, RDS, S3 buckets, CloudFront, IAM roles;
2. runs `scripts/build_push_image.sh` and `scripts/build_push_lambda.sh`
   (`docker`/`podman` builds `linux/amd64`, logs in to ECR itself, pushes `<git-sha>` tags);
3. creates the ECS task definition/service and waits for steady state;
4. creates the Lambda function, bucket notification, CloudWatch dashboard and alarms.

A second `make apply` should report no changes.

### 3. Confirm the SNS alarm email

AWS sends a "Subscription Confirmation" email to `alarm_email`. Click
**Confirm subscription**; before that, alarm emails are not delivered.

### 4. Get the URLs and outputs

```bash
terraform -chdir=infra output
terraform -chdir=infra output -raw cloudfront_url   # app URL (HTTPS)
terraform -chdir=infra output -raw alb_url          # API entry point (HTTP)
```

Open the CloudFront URL to use the app. Check the API directly with:

```bash
curl "$(terraform -chdir=infra output -raw alb_url)/"
curl "$(terraform -chdir=infra output -raw alb_url)/health"
```

### 5. Optional: verify the full flow locally

```bash
make smoke        # uses cloudfront_url output, or BASE_URL=https://... make smoke
```

### 6. Configure GitHub Actions (OIDC, no static keys)

Repository **Settings → Secrets and variables → Actions**. Do not commit these
values.

| Kind | Name | Value |
|---|---|---|
| Secret | `AWS_ROLE_ARN` | `terraform -chdir=bootstrap output -raw github_deploy_role_arn` |
| Variable | `AWS_REGION` | same region as `infra/terraform.tfvars` |
| Variable | `ECR_REPOSITORY` | `terraform -chdir=infra output -raw ecr_repository_name` (the **name**, `<prefix>-api`, not the URL) |
| Variable | `ECS_CLUSTER` | `terraform -chdir=infra output -raw ecs_cluster_name` (`<prefix>-cluster`) |
| Variable | `ECS_SERVICE` | `terraform -chdir=infra output -raw ecs_service_name` (`<prefix>-api`) |
| Variable | `TASK_DEFINITION_FAMILY` | `terraform -chdir=infra output -raw ecs_task_definition_family` (`<prefix>-api`) |
| Variable | `CONTAINER_NAME` | `api` (`terraform -chdir=infra output -raw ecs_container_name`) |
| Variable | `APP_URL` | `terraform -chdir=infra output -raw cloudfront_url` |

With the GitHub CLI (run from the repo root after `make apply`):

```bash
gh secret set AWS_ROLE_ARN --body "$(terraform -chdir=bootstrap output -raw github_deploy_role_arn)"
gh variable set AWS_REGION --body "ap-south-1"
gh variable set ECR_REPOSITORY --body "$(terraform -chdir=infra output -raw ecr_repository_name)"
gh variable set ECS_CLUSTER --body "$(terraform -chdir=infra output -raw ecs_cluster_name)"
gh variable set ECS_SERVICE --body "$(terraform -chdir=infra output -raw ecs_service_name)"
gh variable set TASK_DEFINITION_FAMILY --body "$(terraform -chdir=infra output -raw ecs_task_definition_family)"
gh variable set CONTAINER_NAME --body "$(terraform -chdir=infra output -raw ecs_container_name)"
gh variable set APP_URL --body "$(terraform -chdir=infra output -raw cloudfront_url)"
```

Trigger the workflow once with **Actions → Deploy TicketDesk API → Run
workflow** (`workflow_dispatch`), or push any commit to `main`.

### What the pipeline does

`.github/workflows/deploy.yml` runs on `push` to `main` and
`workflow_dispatch`, with `id-token: write` / `contents: read`, a non-cancelling
concurrency group, and one job so any failure stops everything after it:

1. checkout (`fetch-depth: 0`)
2. Python 3.12 setup, `pip install -r app/requirements-dev.txt`, unit tests
3. gitleaks secret scan (fails on findings)
4. AWS credentials via OIDC (`secrets.AWS_ROLE_ARN`, `vars.AWS_REGION`)
5. ECR login, container image build `--platform linux/amd64`, push
   `<ECR_REGISTRY>/<ECR_REPOSITORY>:<GITHUB_SHA>`
6. read the current task definition (`TASK_DEFINITION_FAMILY`), replace the
   `CONTAINER_NAME` container image with the new SHA tag using `jq`, strip
   read-only fields, `register-task-definition`, `update-service
   --force-new-deployment`, `aws ecs wait services-stable`
7. `python3 scripts/smoke_test.py "$APP_URL"` (fails the job on any error)

Limits by design:

- The pipeline only redeploys the **API container image**. Frontend, Lambda,
  and infrastructure changes go through `terraform apply`.
- The bootstrap deploy role has no Terraform state or plan/apply permissions.
- After a pipeline run, `terraform plan` may show the ECS service's task
  definition revision drifting (the pipeline moved the live service to a newer
  revision than the one Terraform last recorded). Pull the latest `main` and run
  `make apply` if you need Terraform to reconcile; it creates/uses a task
  definition with the **same commit SHA image** and makes the service match
  Terraform again. Running `terraform apply` from an older checkout would roll
  the service back to that older image tag.
- The deploy role trust only allows `repo:<github_repo>:ref:refs/heads/main`,
  so `workflow_dispatch` must be run on `main`.

---

## Local development

### Tests (no AWS credentials, no PostgreSQL server needed)

```bash
python3 -m venv .venv
.venv/bin/pip install -r app/requirements-dev.txt
.venv/bin/python -m pytest app/tests lambda/tests -q
# or, after activating .venv:
make test
```

Tests use SQLite in-memory, mocked S3/SSM/Secrets Manager clients, and an
in-memory S3 for the Lambda tests. They cover ticket validation and CRUD, list
filtering, forward-only status transitions (409 on skip/back), comments,
dashboard counts, presign validation/metadata/replacement, runtime config
loading/retries, migrations, and thumbnail generation.

### Full local stack (PostgreSQL 16 + API + frontend)

```bash
cp .env.example .env      # optional; defaults work for local CRUD
make local-up             # docker compose or podman-compose up --build -d
# open http://localhost:8000  (frontend served by the API via SERVE_STATIC=true)
# health: http://localhost:8000/health
make local-down
```

- The API container applies `app/migrations/001_init.sql` on startup and
  listens on port 8000 as non-root user `appuser`.
- Local DB credentials in `docker-compose.yml` / `.env.example` are
  development placeholders (`change-me`), not real secrets.
- Basic CRUD, comments, and dashboard work without AWS. For local attachment
  uploads, set `S3_ATTACHMENTS_BUCKET` (and AWS credentials with access to that
  bucket, plus CORS `GET/HEAD/PUT` from `http://localhost:8000`) in `.env`; the
  thumbnail Lambda only runs when deployed in AWS.
- **No-DB mode:** `uvicorn app.main:app --port 8000` with no `DATABASE_URL`
  serves `GET /` and `GET /health` with 200 (`"database":"not_configured"`) and
  returns 503 JSON for `/api/*`.
- **SQLite quick run** (optional): `DATABASE_URL=sqlite:///./local.db
  SERVE_STATIC=true uvicorn app.main:app --port 8000` gives a disposable local
  UI without Postgres; SQLite is only a local/test convenience, production uses
  PostgreSQL.

### Environment variables (local mode, `APP_CONFIG_PREFIX` unset)

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Full SQLAlchemy URL; or use the five `DB_*` variables below |
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` | Build a PostgreSQL URL when `DATABASE_URL` is unset |
| `S3_ATTACHMENTS_BUCKET`, `AWS_REGION` | Attachment bucket and region for presigning (optional locally) |
| `SERVE_STATIC` | `true` serves `frontend/` at `/` (default `false`) |
| `APP_VERSION` | Shown by `GET /` when the frontend is not served (default `dev`; ECS sets it to the image tag) |
| `APP_CONFIG_PREFIX` | `/<prefix>/config` — switches to AWS runtime configuration mode |

---

## Runtime configuration and secrets flow

Locally, configuration comes from environment variables. On ECS the task
definition sets `APP_CONFIG_PREFIX=/<prefix>/config` (plus `AWS_REGION`,
`SERVE_STATIC=false`, `APP_VERSION=<image-tag>`) and no credentials.

1. At startup the app uses the **ECS task role** (AWS SDK default credential
   chain) to call `ssm:GetParametersByPath` on `/<prefix>/config/`.
2. SSM parameters are standard-tier `String` values (no secrets):
   `db_host`, `db_port`, `db_name`, `db_secret_arn`, `s3_attachments_bucket`,
   `aws_region`.
3. The app calls `secretsmanager:GetSecretValue` on the exact `db_secret_arn`
   with the same task role and reads `username` / `password` from the JSON.
4. It builds a `postgresql+psycopg` URL with `sslmode=require`, retries
   SSM/Secrets/RDS with exponential backoff for up to ~120 seconds (RDS may
   still be starting), then applies pending migrations under a PostgreSQL
   advisory lock and starts serving.

Why there is no password in the repo or Terraform: RDS creates and rotates the
master password with `manage_master_user_password = true`; Terraform only
stores the secret **ARN**. The task role can read only that secret, only its
SSM config path, and only the attachment bucket prefixes. No application logs
or Terraform outputs contain the password or presigned URLs.

IAM scoping (no `Action: "*"` with `Resource: "*"`; the only `Resource: "*"`
is the AWS-required `ecr:GetAuthorizationToken`):

- **Task execution role** `<prefix>-api-exec-role`: ECR pull on `<prefix>-api`,
  logs `CreateLogStream`/`PutLogEvents` on `/ecs/<prefix>-api`.
- **Task role** `<prefix>-api-task-role`: SSM `GetParametersByPath` on
  `/<prefix>/config` and `/*`, Secrets Manager `GetSecretValue` on the RDS
  secret ARN, S3 `GetObject`/`PutObject`/`DeleteObject` on
  `attachments/*`, S3 `GetObject` on `thumbnails/*`.
- **Lambda role** `<prefix>-thumbnail-role`: logs on
  `/aws/lambda/<prefix>-thumbnail`, S3 `GetObject` on `attachments/*`, S3
  `PutObject` on `thumbnails/*`.
- **GitHub deploy role** `<prefix>-github-deploy`: ECR push/pull on the API
  repo, ECS task definition register/describe for family `<prefix>-api*`,
  ECS update/describe on service `<prefix>-cluster/<prefix>-api`, and
  `iam:PassRole` for the two ECS task roles only (condition
  `iam:PassedToService = ecs-tasks.amazonaws.com`).

---

## Application

### Features

- Create tickets (title, description, category, priority); new tickets are `OPEN`.
- List tickets newest first, filter by status/priority/category (AND, optional).
- Ticket detail with chronological comments, status progression, attachment.
- Forward-only status flow: `OPEN → IN_PROGRESS → RESOLVED → CLOSED` (no skips,
  no going back; invalid transitions return 409). No delete endpoints.
- Comments (flat, chronological, max 2000 chars; author fixed to `demo-user`).
- One attachment per ticket. Uploads use a 300-second presigned S3 PUT from the
  browser; the API never sees file bytes. Replacing an attachment upserts the
  row and best-effort deletes the old S3 objects. Allowed types: `image/png`,
  `image/jpeg`, `image/gif`, `image/webp`, `application/pdf`; 10 MB client limit.
- Images get a Lambda-generated 320×320-max JPEG thumbnail at
  `thumbnails/{ticket_id}/{attachment_uuid}.jpg`; PDFs have no thumbnail. The
  detail endpoint returns a presigned `thumbnail_url` only when that object
  exists (`HeadObject`).
- Dashboard counts by status and by priority (all keys always present).
- No authentication/login: fixed stub author `demo-user`.

Enumerated values:

- Status: `OPEN`, `IN_PROGRESS`, `RESOLVED`, `CLOSED`
- Priority: `LOW`, `MEDIUM`, `HIGH`, `URGENT`
- Category: `HARDWARE`, `SOFTWARE`, `NETWORK`, `ACCESS`, `OTHER`

### API endpoints

| Method & path | Behaviour |
|---|---|
| `GET /` | On the ALB (static serving off): `{"service":"ticketdesk-api","status":"ok","version":"<image-tag>"}`. With `SERVE_STATIC=true` it serves `frontend/index.html`. Behind CloudFront, `/` is the S3 frontend. |
| `GET /health` | 200 if serving (checks `SELECT 1` when DB configured; `database: "ok"` or `"not_configured"`); 503 `{"status":"unhealthy",...}` if the DB check fails. |
| `POST /api/tickets` | `{title, description, category, priority}` → 201 ticket (`status: OPEN`). 400 on invalid input. |
| `GET /api/tickets?status=&priority=&category=` | Optional filters ANDed, newest first; invalid filter values → 400. |
| `GET /api/tickets/{id}` | Ticket + `comments` (oldest first) + `attachment` (object or null). Attachment has `filename`, `content_type`, presigned `download_url` (300 s), and `thumbnail_url` (presigned, or null). 404 if missing. |
| `PATCH /api/tickets/{id}/status` | `{status}`; only the next status in the chain is accepted. 400 unknown status, 409 invalid transition, 404 missing ticket. Updates `updated_at`. |
| `GET /api/tickets/{id}/comments` | Chronological comments. |
| `POST /api/tickets/{id}/comments` | `{body}` 1–2000 chars → 201 comment with author `demo-user`. |
| `POST /api/tickets/{id}/attachment/presign` | `{filename, content_type}` → `{upload_url, method:"PUT", headers:{"Content-Type":...}, key}`. Sanitises the filename to its basename with characters outside `[A-Za-z0-9._-]` removed. Replaces any previous attachment row and best-effort deletes old objects. 400 invalid input, 404 missing ticket, 503 if attachment storage is not configured. |
| `GET /api/dashboard/counts` | `{by_status:{OPEN,IN_PROGRESS,RESOLVED,CLOSED}, by_priority:{LOW,MEDIUM,HIGH,URGENT}}`, including zeros. |

Errors are JSON `{"detail":"..."}`. Any `/api/*` request returns 503 when no
database is configured. Validation errors return 400.

Migrations: `app/migrations/001_init.sql` is applied at startup by a small
versioned, idempotent SQL runner (`schema_migrations` table + PostgreSQL
advisory lock) rather than Alembic. It creates all tables, checks, indexes, and
the unique attachment-per-ticket constraint from an empty database and is safe
to rerun.

---

## Observability and operations

| What | Name / how |
|---|---|
| ECS logs | `/ecs/<prefix>-api` (stream prefix `ecs`), retention `log_retention_days` (default 7) |
| Lambda logs | `/aws/lambda/<prefix>-thumbnail`, same retention |
| Dashboard | `<prefix>-dashboard` (CloudWatch) |
| Alarms | `<prefix>-alb-5xx` (ELB + target 5xx sum ≥ 1 per minute), `<prefix>-unhealthy-targets` (max ≥ 1 per minute), `<prefix>-rds-cpu` (avg > 75% for 5 minutes) |
| SNS topic | `<prefix>-alarms` — email subscription to `alarm_email`; alarms send both alarm and OK actions; missing data is treated as not breaching |
| Backend service | ECS service `<prefix>-api`, cluster `<prefix>-cluster`, target group `<prefix>-api-tg` (health check `GET /health`, 200) |
| Database | RDS `<prefix>-db`, PostgreSQL 16, `db.t4g.micro`, 20 GB gp3, encrypted, private, 7-day automated backups, no final snapshot, no deletion protection |
| Config | SSM `/<prefix>/config/{db_host,db_port,db_name,db_secret_arn,s3_attachments_bucket,aws_region}` |
| State buckets | `<prefix>-frontend-<account-id>`, `<prefix>-attachments-<account-id>` (both private, SSE-S3, `force_destroy`) |

Dashboard widgets: ALB request count, ALB 5xx error rate (metric math over
`HTTPCode_ELB_5XX_Count`, `HTTPCode_Target_5XX_Count`, `RequestCount`), ALB
`TargetResponseTime`, ECS `CPUUtilization` + `MemoryUtilization`, RDS
`CPUUtilization` + `DatabaseConnections`.

### Smoke test

```bash
make smoke                              # default: infra cloudfront_url output
BASE_URL=http://<alb-dns> make smoke    # or any base URL
python3 scripts/smoke_test.py https://<distribution>.cloudfront.net
```

`scripts/smoke_test.py` is stdlib-only and checks: `/health` + `/`, ticket
creation (`[smoke]` title), filtered list, full status workflow, invalid
transition 409, comment create/read, dashboard keys and CLOSED count, then a
real presigned PNG upload → poll up to 60 s for `thumbnail_url` → fetch JPEG
thumbnail → fetch original via `download_url`. It exits non-zero on any
failure and prints a concise PASS/FAIL summary. Smoke runs create real tickets
and attachments; there is no delete endpoint, so they remain in the app.

### Load test (k6)

```bash
make load-test                          # default: cloudfront_url
BASE_URL=https://... make load-test
```

`scripts/load_test.js` ramps 0→20 VUs in 30 s, holds 5 minutes, ramps down
30 s. It mixes `/health`, `/api/tickets`, `/api/dashboard/counts` and creates a
`[load]` ticket every 10th iteration (no attachment uploads). Threshold:
`http_req_failed` rate < 1% (goal: zero errors); k6 prints the summary.

---

## Teardown

### Destroy the application stack

```bash
make destroy          # terraform -chdir=infra destroy
```

- RDS deletion takes several minutes; CloudFront deletion also takes a few
  minutes. ECS tasks are stopped first.
- S3 frontend/attachments buckets are emptied and deleted (`force_destroy`);
  ECR repositories and their images are force-deleted; log groups, dashboard,
  alarms, SNS topic/subscription, Lambda, ALB, VPC endpoints/ENIs, security
  groups, SSM parameters, and SSM/Secrets IAM policies are removed. RDS uses
  `skip_final_snapshot = true` and `deletion_protection = false`. RDS cleans up
  its managed master secret; if Secrets Manager still lists it as pending
  deletion, it is not used by the app and can optionally be removed with
  `aws secretsmanager delete-secret --secret-id <arn> --force-delete-without-recovery`.
- Build/push `null_resource`s are no-ops on destroy.
- **What remains:** the bootstrap stack — S3 state bucket, DynamoDB lock table,
  the GitHub deploy role, and the GitHub OIDC provider (if bootstrap created
  it). Remote Terraform state remains in the state bucket, which is required
  for the next `make init` / `make apply`.

### Zero-billing final teardown

After `make destroy` has finished, destroy bootstrap too:

```bash
terraform -chdir=bootstrap destroy
```

This removes the state bucket (`force_destroy = true`), lock table, deploy
role, and the OIDC provider **only if bootstrap created it**. A reused
`existing_oidc_provider_arn` is left untouched. The bootstrap stack uses local
state in `bootstrap/terraform.tfstate` (gitignored); keep that file until
bootstrap is destroyed, and delete it afterwards if you want.

> **Warning:** destroying the bootstrap stack deletes the remote state bucket.
> Never destroy bootstrap before the `infra/` stack is destroyed — you would
> lose the Terraform state needed to clean up (or manage) the AWS resources.
> If you plan to redeploy later, you must re-run `make bootstrap`, `make init`,
> and `make apply` from scratch.

To prove rebuild: `make rebuild` runs destroy then apply; the same commit SHA
images are rebuilt and pushed and the app comes back. Push the rebuilt commit
(if needed) or run `workflow_dispatch` to confirm CI/CD still deploys.

---

## Troubleshooting

| Symptom | What to check |
|---|---|
| Terraform fails running `scripts/git_sha.sh` | No git repo or no commit. Run inside a git repo with at least one commit on `HEAD`. |
| ECS task stops / service never stabilises | `aws ecs describe-services --cluster <prefix>-cluster --services <prefix>-api` → `events` and `stoppedReason`; `aws logs tail /ecs/<prefix>-api --follow`. Typical causes: cannot reach SSM/Secrets/RDS within the 120 s startup window, task role/execution role missing permissions, image pull failing through the VPC endpoints, app crash (migrations/DB auth). Tasks run `uvicorn` on port 8000 with no arguments. |
| ALB targets unhealthy | Target group health check is `GET /health` expecting 200. Check ECS logs for startup errors, that `app-sg` allows 8000 from `alb-sg`, `rds-sg` allows 5432 from `app-sg`, `vpce-sg` allows 443 from `app-sg`, and the SSM parameters exist under `/<prefix>/config/`. `curl <alb_url>/health`. |
| CloudFront 403 | Frontend object missing from `<prefix>-frontend-<account-id>` (check `aws s3 ls`), or OAC bucket policy/distribution ARN mismatch. `terraform apply` uploads `frontend/` with `for_each = fileset(...)`; rerun apply after rebuilding frontend assets. |
| CloudFront 502/504 | CloudFront origin is ALB DNS over HTTP port 80. Check ALB listener exists and targets are healthy; test `<alb_url>/health` directly. |
| Presigned PUT returns 403 | The `Content-Type` header sent to S3 must exactly match the presigned `headers` (`content_type` passed to `/attachment/presign`). URL expires after 300 s. Upload only to the returned `upload_url` with the returned headers. If the browser reports CORS, verify the attachments bucket CORS allows `GET/HEAD/PUT`, headers `*`, origins `*` and that the request is not blocked by an extension; a true 403 from S3 is usually a signature/content-type mismatch, clock skew, or expired URL. |
| Upload succeeds but no thumbnail | Check `/aws/lambda/<prefix>-thumbnail` logs. Verify the bucket notification exists (S3 → Properties → Event notifications), Lambda permission allows `s3.amazonaws.com` from the attachments bucket, and the object key starts with `attachments/`; PDFs are skipped by design, corrupt/unsupported images are skipped with a log line. The UI polls for 30 s, smoke test for 60 s. Also confirm the task role has `s3:GetObject` on `thumbnails/*` (needed for `HeadObject`/presign). |
| Alarm emails not arriving | Confirm the SNS subscription from the email sent to `alarm_email`. Check the SNS topic `<prefix>-alarms` subscriptions. |
| GitHub Actions can't assume role | Trust requires `repo:<github_repo>:ref:refs/heads/main` with audience `sts.amazonaws.com`, and the run must be on `main`. Recheck `github_repo` in `bootstrap/terraform.tfvars` and repo secret/variables. |
| `make init` fails on backend | Bootstrap not applied, wrong AWS profile/region, or the state bucket/lock table are missing. `terraform -chdir=bootstrap output`. |
| Container build fails on Apple Silicon / wrong platform | Terraform and the workflow build `linux/amd64`; ensure amd64 emulation (Docker buildx/QEMU or Podman) is enabled. |
| `terraform plan` shows ECS task definition revision drift after CI | Expected when CI redeploys outside Terraform. Pull the latest `main` and run `make apply` to reconcile to the same commit SHA image. |
| RDS takes long on first apply | Normal (several minutes). ECS waits for RDS and the app retries startup up to 120 s. |

---

## Design decisions

- **Python/FastAPI default stack** with a thin app (no repository/service
  ceremony), SQLAlchemy Core/ORM models, Pydantic v2, psycopg 3, boto3.
- **Custom migration runner** (versioned SQL + advisory lock + retry) instead
  of Alembic; one migration file creates the whole schema.
- **CloudFront managed policy IDs:** the CachingDisabled AWS managed cache
  policy ID used here is `4135ea2d-6df8-44a3-9df3-4b5a84be39ad` (verified
  against AWS managed policies; an earlier draft ID was wrong). The origin
  request policy is AllViewerExceptHostHeader
  (`b689b0a8-53d0-40ab-baf2-68738e2966ac`), which forwards query strings so
  API filters work through CloudFront. `/api/*` and `/health` are not cached.
- **Frontend served two ways:** locally the API serves `frontend/` when
  `SERVE_STATIC=true`; in AWS the same files are uploaded to a private S3 bucket
  and served by CloudFront, while `/api/*` and `/health` go to the ALB. The
  CloudFront default behavior uses CachingDisabled so `terraform apply` updates
  to frontend files are visible immediately.
- **Images built by Terraform `local-exec`** using git SHA tags (never
  `latest`) so plain `destroy` → `apply` rebuilds everything. The pipeline
  pushes the API image with the GitHub commit SHA, which is the same tag as
  Terraform would use for that commit. `var.image_tag` can override the tag
  (validated to reject `latest`) for exceptional cases.
- **`force_new_deployment = true`** on the ECS service so a changed image-push
  trigger (for example the same git SHA rebuilt with a changed Dockerfile
  through `image_tag`) redeploys tasks.
- **No NAT gateway:** private tasks only need S3 (gateway endpoint), ECR API +
  Docker, CloudWatch Logs, SSM, and Secrets Manager (interface endpoints), so
  no public subnet is needed for tasks.
- **RDS-managed master password** means no DB password exists in repository
  files, tfvars, Terraform state, or outputs.
- **No authentication** (fixed `demo-user`) and no attachment delete endpoint,
  matching the POC scope.

### Intentionally deferred (out of scope / stretch goals only)

Authentication/login/Cognito and users/roles tables; multiple
projects/tags/search/email/push notifications/localization/admin UI; nested
comment threads; pagination; multiple attachments per ticket; attachment delete
endpoint; HTTPS with custom domain/ACM; ECS autoscaling; blue/green
deployments; scheduled shutdown; DynamoDB application features (only the
Terraform lock table exists); NAT gateway; S3 versioning on application
buckets (only the Terraform state bucket is versioned); custom KMS keys; WAF;
multi-AZ RDS by default (`db_multi_az` variable exists, default `false`);
CI/CD for frontend/Lambda/infrastructure; Terraform apply in GitHub Actions.

---

## Cost notes

Main ongoing charges while the stack is up:

- **RDS** `db.t4g.micro` (single-AZ by default) + 20 GB gp3 + 7-day automated
  backups.
- **ALB** hourly charge plus LCU usage.
- **Fargate** 1 task (`desired_count` default 1, 256 CPU / 512 MB for Python;
  increasing to 2 doubles compute and runs targets in both AZs).
- **Interface VPC endpoints**: five services × two AZs = 10 interface endpoint
  ENIs, each billed hourly plus data processed. This is deliberate: it avoids
  a NAT gateway (which would add its own hourly charge and data processing) and
  keeps tasks fully private.
- Smaller charges: S3 storage/requests, CloudFront data transfer/requests,
  Lambda invocations, CloudWatch logs (7-day retention), 3 alarms, SNS email,
  ECR storage, Secrets Manager secret, SSM standard parameters, DynamoDB
  on-demand lock table, and the bootstrap state bucket.
- Bootstrap resources (state bucket, lock table, deploy role/OIDC) are
  negligible but should still be destroyed for a truly zero-billing account.
- `make destroy` followed by `terraform -chdir=bootstrap destroy` leaves
  nothing billable. Cost allocation tags (`Project`, `Owner`, `Environment`,
  `CostCenter`) are applied to taggable resources via Terraform
  `default_tags`, enabling cost reports by owner/project in AWS Cost Explorer
  or CUR.
