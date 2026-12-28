# TicketDesk POC — After-Development Steps

Runbook to take the repository produced by `BUILD_PROMPT.md` from "code is ready" to "signed off", following the POC brief's milestones M0–M8, the 34-item Deployment Readiness Checklist, and the 5 pass/fail gates.

Placeholders used below: `tkt-<initials>` = your `PREFIX`, `<region>` = your AWS region, `<account-id>` = AWS account ID, `<repo>` = `owner/repo`. Get values from `terraform -chdir=infra output` and `terraform -chdir=bootstrap output`; exact tfvars names are in the repo README / `*.tfvars.example`.

---

## 0. Prerequisites (do on Day 0, before M0)

### Tools

- Git, Docker (running), AWS CLI v2, Terraform >= 1.6, `make`, Python 3.12, `jq`, GitHub CLI `gh` (optional but used below), k6 (for M8).
- Verify:
  ```bash
  git --version && docker info >/dev/null && terraform version && aws --version && python3 --version && jq --version
  docker buildx version || true
  ```

### AWS account

- Use your pod's AWS account/region. Confirm credentials and identity:
  ```bash
  export REGION=<region>          # e.g. ap-south-1
  export PREFIX=tkt-<initials>
  export ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
  aws sts get-caller-identity
  ```
- You need permissions to create VPC, IAM roles/OIDC provider, ECR, ECS/Fargate, ALB, RDS, S3, CloudFront, Lambda, SSM, Secrets Manager, CloudWatch, SNS, DynamoDB and S3 backend resources.
- **Shared-account quotas:** default VPC limit is 5 per region. Each fresher creates one VPC (plus the account's default VPC), so a pod sharing one account can hit `VpcLimitExceeded`. Keep finished stacks destroyed when not demoing, stagger deploys, or request a quota increase.
- **Enable cost allocation tags now** (Billing → Cost allocation tags → activate `Project`, `Owner`, `Environment`, `CostCenter`). Activation takes up to 24 hours; do it on Day 0 so M8 cost reports work.
- Note your alarm email; you must click the SNS confirmation link after `terraform apply`.

### Repository

- Commit the generated repo and push to GitHub `main`. Ensure `.gitignore` excludes `.terraform/`, `*.tfstate*`, `*.tfvars` (except examples), `backend.hcl`, `.env`, build outputs; never commit secrets.
- Check no real secrets in history: `gitleaks detect --source . --redact --verbose` (or `make test` includes equivalent).
- Confirm `STACK` choice matches your stream (Testing/Python → FastAPI; Java → Spring Boot; .NET → ASP.NET Core).

### Bootstrap (Terraform state + GitHub OIDC role — needed before M2)

```bash
cd bootstrap
cp terraform.tfvars.example terraform.tfvars
# edit: prefix, aws_region, github_repo, owner/cost_center if present
# if the shared account already has a GitHub OIDC provider, set existing_oidc_provider_arn
# find it with: aws iam list-open-id-connect-providers
terraform init
terraform apply
terraform output
cd ..
```

Record outputs: `state_bucket_name`, `lock_table_name`, `github_deploy_role_arn`. Bootstrap uses local state (`bootstrap/terraform.tfstate`, gitignored).

### Local verification (before touching AWS)

```bash
make test                 # unit tests, no AWS/DB needed
make local-up             # docker compose: Postgres + API + frontend at http://localhost:8000
make local-down
docker build --platform linux/amd64 -t ticketdesk-api:local .   # or make docker-build if provided
docker run --rm -p 8000:8000 ticketdesk-api:local              # curl http://localhost:8000/ and /health
```
Manually exercise in the browser at `http://localhost:8000`: create ticket, filter list, move status through `OPEN → IN_PROGRESS → RESOLVED → CLOSED`, add comment, dashboard counts. Note local attachment upload needs real S3 env vars; it is verified in M5.

---

# Part 1 — Individual (Days 1–6): M0–M5

## M0 — Deploy by hand in the AWS console (Day 1)

Goal: see every moving part before automating; delete everything afterwards.

1. Build the API image locally (`docker build --platform linux/amd64 -t ticketdesk-api:$(git rev-parse --short HEAD) .`) and push to a **temporary** ECR repo created in the console (e.g. `$PREFIX-m0-api`). Use the git SHA tag.
2. In the console, create the minimal stack — all by hand, note every resource and its key settings:
   - VPC with 2 AZs, 2 public subnets (ALB) and 2 private subnets (ECS) — or use the wizard and record what it creates; IGW + routes; security groups (ALB → app port 8000, app egress).
   - ECS cluster, task definition (Fargate, Linux x86_64, awsvpc, container port 8000, no DB config env so the API starts in no-DB mode), service in private subnets with a NAT/endpoints or accept pull failure? **Simplest by-hand path:** put the service in private subnets and add a NAT gateway or temporarily public IP for M0 only so ECR pull works; you will delete it all today. (The Terraform stack uses VPC endpoints instead — no NAT.)
   - Application Load Balancer (internet-facing, 2 public subnets), target group (IP targets, port 8000, health check `/health`), HTTP listener.
   - CloudWatch log group for the task.
3. Verify:
   ```bash
   curl http://<alb-dns-name>/
   curl http://<alb-dns-name>/health
   ```
   Both return HTTP 200 JSON. Check ECS service has a running task and target group shows healthy.
4. Write down every resource you created (type, name, settings) in your notes — this is the M0 deliverable and the checklist for M2.
5. Delete everything in reverse order: ECS service → cluster → ALB/listener → target group → security groups → subnets → IGW → VPC → ECR repo → log group. Confirm nothing is left running.

**Done when:** ALB URL responded, resource list written down, manual stack deleted.

## M1 — Containerise (Day 2)

1. Inspect `Dockerfile` against checklist items 1–3:
   - multi-stage build; final stage only runtime (no SDK/compiler/pip build tools);
   - non-root `USER` in final stage;
   - `.dockerignore` excludes `.git`, infra, state, docs.
2. Build and test locally:
   ```bash
   SHA=$(git rev-parse HEAD)
   docker build --platform linux/amd64 -t ticketdesk-api:$SHA .
   docker run --rm ticketdesk-api:$SHA id                # expect non-root uid
   docker run --rm --entrypoint sh ticketdesk-api:$SHA -c 'command -v gcc || command -v javac || command -v dotnet || echo no-build-tools'
   docker run --rm -p 8000:8000 ticketdesk-api:$SHA      # curl / and /health
   ```
   Also test with local Postgres (`make local-up`) for CRUD.
3. Push to ECR with SHA tag (use the ECR repo if M2/Terraform already created it; otherwise create a temporary `${PREFIX}-api` repo now and either delete it before M2 or let Terraform import/recreate it — the repo README should say which; easiest is delete the temporary repo after M1 sign-off before `make apply`):
   ```bash
   aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "$ACCOUNT_ID.dkr.ecr.$REGION.amazonaws.com"
   # create repo with scan-on-push if not using Terraform yet:
   aws ecr create-repository --repository-name "$PREFIX-api" --image-scanning-configuration scanOnPush=true --region "$REGION"
   docker tag ticketdesk-api:$SHA "$ACCOUNT_ID.dkr.ecr.$REGION.amazonaws.com/$PREFIX-api:$SHA"
   docker push "$ACCOUNT_ID.dkr.ecr.$REGION.amazonaws.com/$PREFIX-api:$SHA"
   aws ecr describe-repositories --repository-names "$PREFIX-api" --query 'repositories[0].imageScanningConfiguration' --region "$REGION"
   ```
4. Confirm ECR shows the SHA tag (not `latest`) and scanning is enabled.

**Done when:** image in ECR with traceable git SHA tag, scan-on-push enabled, `docker run` works locally.

## M2 — Infrastructure as code (Day 3)

1. Configure `infra`:
   ```bash
   cd infra
   cp terraform.tfvars.example terraform.tfvars
   # edit: prefix, owner, environment, cost_center, aws_region, alarm_email
   cd ..
   make init        # wires S3 backend from bootstrap outputs (or: terraform -chdir=infra init -backend-config=backend.hcl)
   make plan        # review what will be created; expect ~80-100 resources
   make apply       # or: terraform -chdir=infra apply
   ```
   `terraform apply` runs the Docker build/push hooks for the API and Lambda images (Docker must be running) and creates RDS (takes ~5–15 minutes). If the state backend needs manual setup, copy `infra/backend.hcl.example` to `infra/backend.hcl` and fill from bootstrap outputs; keep `backend.hcl` gitignored.
2. Confirm SNS subscription email arrived and click **Confirm subscription**.
3. Get outputs and test:
   ```bash
   terraform -chdir=infra output
   ALB_URL=$(terraform -chdir=infra output -raw alb_url)
   APP_URL=$(terraform -chdir=infra output -raw cloudfront_url)
   curl "$ALB_URL/" && curl "$ALB_URL/health"
   curl "$APP_URL/health"
   ```
4. For M2 sign-off specifically verify Terraform code covers: VPC, 2 public + 2 private subnets across 2 AZs, IGW, route tables, SGs by reference, ALB + listener + target group, ECS cluster/task definition/service, ECR, endpoints, remote state + locking, variables, tags, private-subnet app tasks (`assign_public_ip = false`), no NAT (only ALB in public subnets).
5. Prove destroy/apply now (this is the habit the brief recommends):
   ```bash
   make destroy   # or: terraform -chdir=infra destroy
   make apply     # or: terraform -chdir=infra apply
   ```
   Rebuild must finish with a working URL.

**Done when:** `terraform destroy` leaves nothing, `terraform apply` from nothing produces a working ALB and CloudFront URL; all networking/compute is in Terraform.

## M3 — Database and secrets (Day 4)

1. Verify DB is private and encrypted:
   ```bash
   aws rds describe-db-instances --region "$REGION" --query 'DBInstances[].{Id:DBInstanceIdentifier,Public:PubliclyAccessible,Encrypted:StorageEncrypted,Backup:BackupRetentionPeriod,Secret:MasterUserSecret.SecretArn}' --output table
   ```
   Expect `PubliclyAccessible=false`, `StorageEncrypted=true`, `BackupRetentionPeriod=7`, a Secrets Manager secret ARN.
2. Verify config/secrets flow:
   ```bash
   aws ssm get-parameters-by-path --path "/$PREFIX/config" --region "$REGION" --query 'Parameters[].Name' --output table
   # Should list db_host, db_port, db_name, db_secret_arn, s3_attachments_bucket, aws_region (no password)
   aws secretsmanager describe-secret --secret-id "<db_secret_arn>" --region "$REGION"
   ```
   Inspect the ECS task definition: task role has scoped SSM/Secrets Manager/S3 permissions; execution role only ECR pull + logs. No password in repo or Terraform variables/state (RDS manages it).
3. Verify migrations ran: CloudWatch `/ecs/$PREFIX-api` logs show startup/migration messages; tables exist (can use `aws ecs execute-command`? Not configured — rely on app behaviour and logs).
4. Persistence test:
   - Open CloudFront URL, create a ticket (e.g. "M3 persistence check").
   - Force a restart:
     ```bash
     aws ecs update-service --cluster "$(terraform -chdir=infra output -raw ecs_cluster_name)" --service "$(terraform -chdir=infra output -raw ecs_service_name)" --force-new-deployment --region "$REGION"
     aws ecs wait services-stable --cluster "$(terraform -chdir=infra output -raw ecs_cluster_name)" --services "$(terraform -chdir=infra output -raw ecs_service_name)" --region "$REGION"
     ```
   - Refresh the app: ticket still exists. Also verify the ticket survives `terraform destroy` + `terraform apply`? No — DB is destroyed then; persistence means container restart.
5. Secret scan:
   ```bash
   gitleaks detect --source . --redact --verbose   # or make test if wired
   grep -RniE '(password|secret|AKIA[0-9A-Z]{16})' --exclude-dir=.git --exclude='*.md' . | head   # eyeball for real secrets
   ```
   Repo and examples must contain no credentials.

**Done when:** ticket survives container restart; DB private; password in Secrets Manager; config in Parameter Store read at runtime by task role; no credentials in repo.

## M4 — Frontend (Day 5)

1. Verify S3 bucket is not public:
   ```bash
   FRONTEND_BUCKET=$(terraform -chdir=infra output -raw frontend_bucket_name)
   aws s3api get-public-access-block --bucket "$FRONTEND_BUCKET" --region "$REGION"
   curl -s -o /dev/null -w '%{http_code}\n' "https://$FRONTEND_BUCKET.s3.$REGION.amazonaws.com/index.html"   # expect 403
   ```
2. Open `cloudfront_url` (`terraform -chdir=infra output -raw cloudfront_url`) in a browser:
   - Frontend loads; dashboard counts show; create ticket; filter by status/priority/category; ticket detail; update status; add comment; dashboard updates.
   - DevTools Network shows `/api/*` and `/health` hitting the CloudFront domain (behaviors forwarding to ALB), static files from CloudFront.
3. Verify CloudFront uses OAC (not public bucket): distribution origins → S3 origin has OAC attached; bucket policy references only CloudFront service principal + `SourceArn` of this distribution.

**Done when:** full app works end to end at CloudFront URL and S3 bucket is private.

## M5 — Serverless attachments (Day 6)

1. In the app, open a ticket and attach a PNG/JPG screenshot (e.g. small image). In browser DevTools Network confirm:
   - `POST /api/tickets/{id}/attachment/presign` goes to API (small JSON only);
   - the file bytes `PUT` goes **directly to an S3 URL**, not to the API/CloudFront.
2. Wait a few seconds / let the UI poll; a thumbnail appears on the ticket. Download link works.
3. Verify objects and Lambda:
   ```bash
   BUCKET=$(terraform -chdir=infra output -raw attachments_bucket_name)
   aws s3 ls "s3://$BUCKET/attachments/" --recursive --region "$REGION"
   aws s3 ls "s3://$BUCKET/thumbnails/" --recursive --region "$REGION"
   aws logs tail "/aws/lambda/$(terraform -chdir=infra output -raw lambda_function_name)" --follow --region "$REGION"
   ```
   You should see original under `attachments/{ticket_id}/{uuid}/{filename}` and JPEG under `thumbnails/{ticket_id}/{uuid}.jpg`; Lambda logs show processing (and clean skip for PDF).
4. Confirm API never receives bytes: CloudWatch API logs show no upload payload handling; only presign calls; S3 event triggered Lambda.
5. Test a PDF if desired: upload succeeds and downloads; no thumbnail (expected skip), UI shows file row.

**Done when:** screenshot attached, thumbnail appears end to end; API never touched file bytes.

### End of Day 6 — Individual sign-off demo (10 minutes)

Prepare to show:
1. Architecture in ~1 minute: CloudFront+S3 frontend, ALB public, ECS Fargate private, RDS private, S3 attachments private, Lambda thumbnail, Secrets Manager/Parameter Store, ECR, CloudWatch, IAM, Terraform, CI/CD.
2. `terraform destroy` / `terraform apply` reproducibility (or walk through the code + outputs), remote backend.
3. Live app features through CloudFront.
4. Ticket persistence after ECS redeploy (M3).
5. Presigned upload direct to S3 + thumbnail (M5) in DevTools + S3 prefixes.
6. ECS task logs in CloudWatch; explain a couple of Terraform blocks (facilitator will point at blocks and ask what happens if values change — rehearse this).
7. Point out no secrets in repo, scoped IAM, tags, private DB, SG chaining.

---

# Part 2 — Pod (Days 7–10): M6–M8

Pick one member's deployment as the shared reference; the pod works on that repository/AWS stack for the professional layer. All members should still be able to explain the blocks.

## M6 — CI/CD pipeline (Day 7)

1. Push the repo to GitHub `main` (ensure workflow file present).
2. Configure GitHub repository settings (exact names expected by workflow; check repo README if generated names differ):
   ```bash
   gh secret set AWS_ROLE_ARN --body "$(terraform -chdir=bootstrap output -raw github_deploy_role_arn)"
   gh variable set AWS_REGION --body "$REGION"
   gh variable set ECR_REPOSITORY --body "$(terraform -chdir=infra output -raw ecr_repository_name)"
   gh variable set ECS_CLUSTER --body "$(terraform -chdir=infra output -raw ecs_cluster_name)"
   gh variable set ECS_SERVICE --body "$(terraform -chdir=infra output -raw ecs_service_name)"
   gh variable set TASK_DEFINITION_FAMILY --body "$(terraform -chdir=infra output -raw ecs_task_definition_family)"
   gh variable set CONTAINER_NAME --body "api"
   gh variable set APP_URL --body "$(terraform -chdir=infra output -raw cloudfront_url)"
   ```
   Optionally protect `main` (Settings → Branches) to require the workflow check. Confirm the deploy role trusts only `repo:<repo>:ref:refs/heads/main` via OIDC (no static keys in GitHub).
3. Pipeline run verification — "change one line, push, reach production":
   - Make a tiny visible API change (e.g. the `version`/message string returned by the API or a response field the UI shows), commit, push to `main`.
   - Watch Actions: unit tests → gitleaks → OIDC AWS login → build/push ECR with `${GITHUB_SHA}` → register new ECS task definition revision → update ECS service → wait stable → smoke test.
   - Confirm: new ECR image tagged with the commit SHA; ECS service runs the new task definition revision; `APP_URL/health` + app work; smoke test passed.
   - Note: pipeline redeploys the API container only. Frontend, Lambda, and infra changes use `terraform -chdir=infra apply` (documented in README).
4. Failure-block verification:
   - Break a unit test on `main` temporarily → push → workflow fails at test step and **does not** deploy (ECS task definition revision/image unchanged). Revert/fix.
   - Secret-scan test: commit a fake, clearly non-real secret matching gitleaks (e.g. `AKIAIOSFODNN7EXAMPLE` in a scratch text file) → push → workflow fails at gitleaks and does not deploy. Revert immediately; verify history clean or use a throwaway branch/test committed then reverted (workflow only runs on main; coordinate with pod before pushing temporary bad commits to shared `main`, or do the failure tests on the shared repo during a quiet window). Never use anything resembling a real credential.
5. Verify workflow exits nonzero on failure and job steps are ordered so a failing early step prevents AWS/deploy steps.

**Done when:** one-line change reaches production automatically without touching AWS; failing test/secret scan blocks deploy; smoke test runs post-deploy.

## M7 — Observability (Day 8)

1. Logs:
   ```bash
   aws logs describe-log-groups --log-group-name-prefix "/ecs/$PREFIX" --region "$REGION" --query 'logGroups[].{Name:logGroupName,Retention:retentionInDays}'
   aws logs describe-log-groups --log-group-name-prefix "/aws/lambda/$PREFIX" --region "$REGION" --query 'logGroups[].{Name:logGroupName,Retention:retentionInDays}'
   ```
   Expect retention 7 days (finite, not `null`/never expire).
2. Dashboard: open CloudWatch → Dashboards → `terraform -chdir=infra output -raw dashboard_name`. Confirm widgets exist and show data for:
   - request count and error rate (5xx), response time (`TargetResponseTime`), ECS CPU + memory, RDS CPU + DB connections. Generate a little traffic first (`make smoke`).
3. Alarms + notifications:
   ```bash
   aws sns list-subscriptions-by-topic --topic-arn "$(terraform -chdir=infra output -raw alarm_topic_arn)" --region "$REGION"
   aws cloudwatch describe-alarms --alarm-name-prefix "$PREFIX" --region "$REGION" --query 'MetricAlarms[].{Name:AlarmName,State:StateValue,Actions:AlarmActions}'
   ```
   Confirm the email subscription is **confirmed**; all three alarms have the SNS topic as action: `${PREFIX}-alb-5xx`, `${PREFIX}-unhealthy-targets`, `${PREFIX}-rds-cpu`.
4. Test that alarms actually notify:
   - **Unhealthy targets / 5xx:** temporarily stop the app or scale it down, e.g. `aws ecs update-service --cluster ... --service ... --desired-count 0 --region "$REGION"` (or point the container at a broken command); wait for ALB targets unhealthy / 5xx; confirm alarm email arrives. Restore `--desired-count 1`, wait stable, confirm OK email.
   - **RDS CPU:** either drive DB CPU with a load test / query hammer or trigger the alarm path with `aws cloudwatch set-alarm-state --alarm-name "$PREFIX-rds-cpu" --state-value ALARM --state-reason "manual alarm test" --region "$REGION"` and confirm the email arrives; reset to OK with `set-alarm-state ... OK ...`. (Actual DB stress is nicer if you can do it without breaking the demo stack.)
   - 5xx alarm: if scaling to 0 raises ELB 5xx, check which 5xx alarm metric is configured; alternatively force the app to return 500s briefly (e.g. bad config env on a task def revision) and roll back. The point is the notification arrives from CloudWatch/SNS, not from a human telling you.
5. Confirm logs have no secrets (search CloudWatch log insights for password/secret patterns).

**Done when:** facilitator breaks the app and you find out from an alarm notification, dashboard shows the required metrics, logs retained finitely.

## M8 — Harden and prove it (Days 9–10)

### 8.1 Checklist audit (all 34 items)

Walk Appendix A below; fix anything failing. Focus areas:
- `gitleaks` clean on full history; no credentials in repo.
- IAM: no policy with `"Action": "*"` + `"Resource": "*"`; task/lambda/execution/GitHub roles scoped (verify inline policies + trust policies).
- RDS private + encryption + backups; S3 buckets encrypted + public access blocked + `force_destroy`; logs retention set; tags complete.
- Terraform variables for prefix/owner/cost center/region/email; remote state + locking; no hand-made resources.
- S3 frontend private + CloudFront OAC; presigned upload + Lambda event working after fresh deploy.
- Pipeline blocks on failing test/secret scan; smoke test runs against deployed URL.

### 8.2 Tags

Terraform provider `default_tags` should tag every resource with `Project`, `Owner`, `Environment`, `CostCenter`. Verify:
```bash
aws resourcegroupstaggingapi get-resources --tag-filters Key=Project,Values=TicketDesk --region "$REGION" \
  --query 'ResourceTagMappingList[].ResourceARN' --output table
```
Check Console → Tag Editor / Resource Groups for untagged resources created by the stack (some services don't propagate tags to child resources — fix in Terraform if possible; the four required tags must be on all main resources: VPC/subnets/SGs, ALB/TG, ECS cluster/task/service, ECR, RDS, S3 buckets, CloudFront, Lambda, log groups, alarms, dashboard, SNS, SSM params where supported, DynamoDB state/lock, IAM roles).

### 8.3 IAM and security spot checks

```bash
grep -RniE 'Action\s*=\s*"\*"|Resource\s*=\s*"\*"' infra bootstrap
grep -RniE '"Action":\s*"\*"' infra bootstrap
```
The only allowed `*` is `Resource = "*"` on `ecr:GetAuthorizationToken` (specific action) if present; no `Action: "*"`. Also verify S3 buckets show all four public access blocks true, RDS `PubliclyAccessible=false`, SG rules reference SGs (only ALB inbound 80 open to world), DB password only in Secrets Manager, no secret values in Terraform outputs/logs.

### 8.4 Load sanity check

```bash
k6 version || echo "install k6 first"
BASE=$(terraform -chdir=infra output -raw cloudfront_url)
k6 run -e BASE_URL="$BASE" scripts/load_test.js     # or: make load-test
```
20 virtual users for 5 minutes; success = zero HTTP errors (or error rate below script threshold; brief wants "no errors"). Watch CloudWatch dashboard/alarms and ECS/RDS metrics during and after; record summary (requests, error rate, p95). If errors, inspect ALB 5xx, ECS logs, RDS CPU/connections and fix configuration/sizing before re-running.

### 8.5 Cost report (one page)

- Use AWS Cost Explorer (Billing → Cost Explorer) filtered by tag `Project=TicketDesk` and/or date range covering the POC and region; group by Service (and optionally by tag `Owner`). If tag data is late, use the tag/resource names `$PREFIX-*` and the Cost Explorer service breakdown.
- Write `docs/cost-report.md` (one page): date range, total spend so far, table of top services, the **two most expensive things** (likely RDS, VPC interface endpoints / ALB / Fargate — confirm with actual data), estimated monthly if left running, what was destroyed. Keep it honest and concise.
- Mention: no NAT gateway used; interface VPC endpoints (`ecr.api`, `ecr.dkr`, `logs`, `secretsmanager`, `ssm` × 2 AZs) are a notable fixed cost; RDS `db.t4g.micro` + storage; ALB hourly; Fargate tasks; CloudFront/S3/Lambda pennies. Stretch/optional: AWS Budgets alert.

### 8.6 Destroy → rebuild from zero (the real test)

Do this while a facilitator watches (rehearse once before if possible):
1. Ensure working tree committed, Docker running, AWS credentials active, backend initialized.
2. Note current output URL (will change). Destroy:
   ```bash
   terraform -chdir=infra destroy -auto-approve    # or: make destroy; type yes
   ```
   Wait for RDS/ALB/VPC endpoints deletion. Verify nothing billable remains from the stack:
   ```bash
   aws resourcegroupstaggingapi get-resources --tag-filters Key=Project,Values=TicketDesk --region "$REGION" --output table
   aws ecr describe-repositories --region "$REGION" --query 'repositories[?starts_with(repositoryName, `'$PREFIX'`)].repositoryName'  # empty
   aws s3api list-buckets --query 'Buckets[].Name' | grep "$PREFIX" || echo "no buckets"   # state bucket from bootstrap remains until bootstrap destroy
   ```
   Bootstrap resources (`$PREFIX-tfstate-$ACCOUNT_ID`, `$PREFIX-tflock`, `$PREFIX-github-deploy`, OIDC provider) remain by design for Terraform state/OIDC; document this and destroy them at final teardown (Appendix C).
3. Rebuild with plain Terraform:
   ```bash
   terraform -chdir=infra apply -auto-approve      # or: make apply; Terraform rebuilds API + Lambda images and pushes them
   ```
   Takes ~10–20 minutes (RDS provisioning + Fargate rolling out). Watch: ECR images pushed with current git SHA, Lambda image pushed, RDS available, tasks healthy, outputs present.
4. Verify the app comes back:
   ```bash
   APP_URL=$(terraform -chdir=infra output -raw cloudfront_url)
   curl "$APP_URL/health"
   BASE_URL="$APP_URL" python3 scripts/smoke_test.py "$APP_URL"    # or make smoke
   ```
   Open URL in browser; confirm full app + attachment thumbnail works. Re-confirm SNS subscription if the topic was recreated (email confirm link again; SNS email subscriptions are not preserved across recreate).
5. If a step fails, read ECS stopped task reason + CloudWatch logs first before changing anything; fix root cause in Terraform/scripts and repeat destroy/apply.

### 8.7 README validation

- Clone the repo into a fresh temp directory, follow README from top to bottom with a podmate/another fresher; fix every ambiguous step or missing command. README must let a new joiner deploy from scratch, including bootstrap, variables, GitHub Actions setup, teardown.

### 8.8 Demo day / final gates

- Walk all 34 checklist items (Appendix A) and confirm evidence for each.
- Confirm 5 pass/fail gates:
  1. No credentials/keys/passwords in repo (gitleaks output).
  2. No IAM policy with `"Action": "*"` on `"Resource": "*"`.
  3. Database not reachable from internet (`PubliclyAccessible=false`, private subnets, SG rules).
  4. Stack rebuilds from zero using documented commands (just demonstrated).
  5. `terraform destroy` leaves nothing billable from app stack (plus final bootstrap teardown).
- Note stretch goals are optional only after all 34 pass; do not attempt if any core item is shaky.

---

## Appendix A — 34-item checklist audit

| # | Item | How to verify |
|---|---|---|
| 1 | Multi-stage Dockerfile | Inspect `Dockerfile` stages; final stage runtime only |
| 2 | Non-root user | `docker run --rm <image> id` shows non-root; `USER` in final stage |
| 3 | No SDK/compiler/build tools in final image | `docker run --rm --entrypoint sh <image> -c 'which gcc javac dotnet pip'` (stack-dependent; none for build toolchain) |
| 4 | Image tagged with git SHA, not latest | ECR list-images shows full SHA tag; task definition image URI ends `:<sha>` |
| 5 | ECR scan on push | `aws ecr describe-repositories --repository-names "$PREFIX-api"` → `scanOnPush: true` |
| 6 | All infra in Terraform | Repo review; no console-created resources; tagging API shows only Terraform stack |
| 7 | Remote state with locking | `infra` backend S3 + DynamoDB table; `terraform -chdir=infra init` uses backend.hcl; bootstrap outputs |
| 8 | No hardcoded env-specific values | Review tfvars/variables; app reads config at runtime from SSM/env |
| 9 | `terraform destroy` then `apply` rebuilds whole stack | Run M8.6; working URL + smoke test pass |
| 10 | App container in private subnet | ECS service subnets private, `assign_public_ip=false`; task ENI has private IP |
| 11 | Only ALB in public subnet | Public subnets contain ALB only; no NAT; endpoints in private subnets; review Terraform |
| 12 | SGs reference other SGs, not `0.0.0.0/0` | Review SG rules: ALB→app, app→rds, app→vpce by SG; only ALB inbound 80 world |
| 13 | Health check configured, target healthy | Target group health check `/health`; `aws elbv2 describe-target-health --target-group-arn <tg>` shows healthy |
| 14 | At least two AZs used | ALB + subnets + RDS subnet group span 2 AZs (Terraform outputs/console) |
| 15 | Reachable through ALB URL | `curl $(terraform -chdir=infra output -raw alb_url)/` → 200 |
| 16 | DB private, `publicly_accessible=false` | `aws rds describe-db-instances` shows false; private subnets; SG from app only |
| 17 | DB password in Secrets Manager | RDS `MasterUserSecret` ARN present; secret exists; not in repo/state vars |
| 18 | App config in Parameter Store read at runtime | SSM params under `/$PREFIX/config`; API task fetches via task role; change setting and see effect/app logs |
| 19 | No credentials in repo, scan passes | `gitleaks detect --source . --redact --verbose` clean |
| 20 | Encryption at rest on DB and buckets | RDS `StorageEncrypted=true`; S3 buckets default SSE-S3 (get-bucket-encryption) |
| 21 | Automated backups, non-zero retention | RDS `BackupRetentionPeriod=7` |
| 22 | Frontend via CloudFront, S3 not public | CloudFront URL works; S3 public access block all true; direct S3 URL returns 403; OAC bucket policy |
| 23 | Attachments uploaded via presigned URL, not API | DevTools shows PUT directly to S3; API logs show presign only; attachment row/keys |
| 24 | Lambda triggered by S3 upload, works E2E | Upload image → thumbnail appears; S3 `thumbnails/` object exists; Lambda logs show processing |
| 25 | Push to main deploys automatically without manual AWS steps | M6 change-one-line test; GitHub Actions run green; new ECS task def deployed |
| 26 | Failing test or secret scan blocks deploy | M6 failure tests; workflow fails before ECS update; service unchanged |
| 27 | Smoke test runs against deployed env post-deploy | Workflow smoke step passes against `APP_URL`; `make smoke` passes |
| 28 | CloudWatch logs finite retention | `aws logs describe-log-groups --log-group-name-prefix` shows retentionInDays 7 for API and Lambda |
| 29 | Dashboard: requests, errors, latency, CPU/mem (+ DB conns) | Open `$PREFIX-dashboard`; widgets populated after traffic |
| 30 | Three alarms wired to notification target | `${PREFIX}-alb-5xx`, `${PREFIX}-unhealthy-targets`, `${PREFIX}-rds-cpu` have SNS actions; test notification received |
| 31 | Every resource tagged Project, Owner, Environment, CostCenter | Tagging API + Tag Editor; Terraform `default_tags` |
| 32 | IAM task role scoped, no `*`/`*` | Review inline policies; grep Terraform; task role only SSM config path, exact secret ARN, S3 attachment/thumbnail prefixes |
| 33 | Spend within budget + one-page cost report | `docs/cost-report.md` complete with top two costs; no runaway resources |
| 34 | README deployable by new joiner | M8.7 fresh clone walkthrough with podmate |

---

## Appendix B — Troubleshooting quick reference

**Always check ECS stopped task reason + logs first.**
```bash
CLUSTER=$(terraform -chdir=infra output -raw ecs_cluster_name)
SERVICE=$(terraform -chdir=infra output -raw ecs_service_name)
aws ecs describe-services --cluster "$CLUSTER" --services "$SERVICE" --region "$REGION" \
  --query 'services[0].{Running:runningCount,Desired:desiredCount,Events:events[0:5].message}'
TASK=$(aws ecs list-tasks --cluster "$CLUSTER" --service-name "$SERVICE" --desired-status STOPPED --region "$REGION" --query 'taskArns[0]' --output text)
aws ecs describe-tasks --cluster "$CLUSTER" --tasks "$TASK" --region "$REGION" \
  --query 'tasks[0].{StoppedReason:stoppedReason,Containers:containers[].reason}'
aws logs tail "/ecs/$PREFIX-api" --follow --region "$REGION"
```

| Symptom | First checks |
|---|---|
| ECS tasks keep stopping / circuit breaker rolls back | `stoppedReason`, API log group: DB connect/migration error, missing IAM permission on SSM/Secrets/S3, wrong secret ARN, DB not ready; check SG `app-sg`→`rds-sg`; startup retries ~120s |
| Target group unhealthy / ALB 502/503 | `/health` returns 200 in task logs; app listening on port 8000 in all stacks; SG `alb-sg`→`app-sg` port 8000; target group port 8000; `/health` path |
| ECS task cannot pull image / cannot reach AWS APIs | Interface endpoints in both private subnets + S3 gateway endpoint; `vpce-sg` allows 443 from `app-sg`; endpoint private DNS; VPC DNS support/hostnames enabled; task SG egress 443 to `vpce-sg` |
| CloudFront 403 on `/` | OAC config, bucket policy `AWS:SourceArn` matches distribution ARN, `index.html` uploaded, default root object |
| CloudFront 502/504 on `/api/*` or `/health` | ALB DNS custom origin reachable, behavior origin is ALB, allowed methods include method, ALB listener 80, ALB SG inbound 80 |
| Presigned PUT 403 in browser | `Content-Type` header matches presign response, URL not expired (300s), CORS on attachments bucket allows PUT + header `*`, clock skew |
| Attachment uploaded but no thumbnail | Lambda log group `/aws/lambda/$PREFIX-thumbnail`; S3 event notification prefix `attachments/`; Lambda permission source ARN/account; file is supported image; API computes same thumbnail key |
| Smoke test fails on thumbnail poll | Lambda cold start / Pillow import; S3 notification; API HeadObject permission on `thumbnails/*`; increase patience or inspect Lambda logs |
| `terraform apply` fails on null_resource image build | Docker daemon running, AWS CLI v2 present, `aws ecr get-login-password` works, ECR repo created first (depends_on), platform linux/amd64 |
| Terraform state lock / backend errors | Confirm AWS creds/region; don't delete lock table; wait or `terraform force-unlock <id>` only when certain no apply is running |
| VPC limit exceeded | Shared account has 5 VPC quota; destroy unused stacks or request quota increase |
| SNS alarm emails missing | Subscription PendingConfirmation — click link in email; test with `aws cloudwatch set-alarm-state`; check SNS topic policy |
| `terraform destroy` leaves S3/ECR/ENIs | Ensure `force_destroy=true`/`force_delete=true`; delete stuck objects; ENIs released when endpoints/ALB/RDS finish deleting; wait/re-run destroy |
| Alarm on RDS CPU not firing in demo | Drive DB CPU with load or use `set-alarm-state` to prove notification path; ensure `treat_missing_data=notBreaching` |
| Secret scan flags example/test values | Use clearly fake placeholders; never commit anything derived from real credentials; rewrite history only if a real secret leaked (then rotate it immediately) |

---

## Appendix C — Final zero-billing teardown (after demo/sign-off)

Do this after the final demo and after saving outputs/screenshots/cost report:

1. Destroy application stack:
   ```bash
   terraform -chdir=infra destroy -auto-approve    # or make destroy
   ```
   Wait for RDS deletion (several minutes) and VPC endpoints/ENIs/ALB cleanup. If destroy fails, fix the reported resource and rerun; do not abandon half-destroyed resources.
2. Destroy bootstrap stack (state bucket, lock table, GitHub deploy role, OIDC provider if you created it):
   ```bash
   terraform -chdir=bootstrap destroy -auto-approve
   ```
   Keep `bootstrap` for last because Terraform `infra` needs the backend to destroy. If another fresher shares the account's GitHub OIDC provider, coordinate before teardown: do not delete a provider someone else still uses (if your bootstrap created the account's only provider and others reference it, either let it survive by removing it from bootstrap config/state before destroy, or destroy only after the whole pod is done).
3. Verify no billable leftovers:
   ```bash
   aws resourcegroupstaggingapi get-resources --tag-filters Key=Project,Values=TicketDesk --region "$REGION" --output table
   aws s3api list-buckets --query 'Buckets[?starts_with(Name, `'$PREFIX'`)].Name' --output table
   aws ecr describe-repositories --region "$REGION" --query 'repositories[?starts_with(repositoryName, `'$PREFIX'`)].repositoryName'
   aws ecs list-clusters --region "$REGION" --query 'clusterArns[?contains(@, `'$PREFIX'`)]'
   aws rds describe-db-instances --region "$REGION" --query 'DBInstances[?starts_with(DBInstanceIdentifier, `'$PREFIX'`)].DBInstanceIdentifier'
   aws logs describe-log-groups --log-group-name-prefix "/ecs/$PREFIX" --region "$REGION"
   aws cloudwatch describe-alarms --alarm-name-prefix "$PREFIX" --region "$REGION"
   ```
   Check Billing/Cost Explorer next day; optionally remove local `terraform.tfvars`, `backend.hcl`, `bootstrap/terraform.tfstate*` from your machine if done, and prune local Docker images (`docker image prune`).
4. Record in cost report/notes what was destroyed and when.

---

## Stretch goals (only after all 34 checklist items pass)

Optional, not required: HTTPS custom domain + ACM (+2), ECS autoscaling under load (+2), Cognito login replacing stub auth (+2), blue/green with automatic rollback (+3), nightly shutdown/morning start scheduler (+1), RDS→DynamoDB branch write-up (+2). Do not start these if any core checklist item is failing — a broken stretch goal costs more than a missing one.
