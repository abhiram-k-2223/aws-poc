SHELL := /bin/bash

PYTHON ?= python3
BASE_URL ?=
COMPOSE ?= $(shell if command -v docker >/dev/null 2>&1; then echo "docker compose"; elif command -v podman-compose >/dev/null 2>&1; then echo "podman-compose"; else echo "docker compose"; fi)
TF_DIR := infra
BOOTSTRAP_DIR := bootstrap

.PHONY: test local-up local-down bootstrap init plan apply destroy rebuild smoke load-test

test:
	$(PYTHON) -m pytest app/tests lambda/tests -q

local-up:
	$(COMPOSE) up --build -d

local-down:
	$(COMPOSE) down

bootstrap:
	terraform -chdir=$(BOOTSTRAP_DIR) init
	terraform -chdir=$(BOOTSTRAP_DIR) apply

init:
	@set -euo pipefail; \
	if [ -f "$(TF_DIR)/backend.hcl" ]; then \
		echo "Using $(TF_DIR)/backend.hcl"; \
		terraform -chdir="$(TF_DIR)" init -backend-config=backend.hcl; \
	else \
		bucket="$$(terraform -chdir="$(BOOTSTRAP_DIR)" output -raw state_bucket_name)"; \
		table="$$(terraform -chdir="$(BOOTSTRAP_DIR)" output -raw lock_table_name)"; \
		region="$$(sed -n 's/^[[:space:]]*aws_region[[:space:]]*=[[:space:]]*"\([^"]*\)".*/\1/p' "$(TF_DIR)/terraform.tfvars" 2>/dev/null | head -n 1 || true)"; \
		region="$${region:-$${AWS_REGION:-}}"; \
		if [ -z "$$region" ]; then \
			echo "aws_region not found: set it in $(TF_DIR)/terraform.tfvars or export AWS_REGION" >&2; \
			exit 1; \
		fi; \
		terraform -chdir="$(TF_DIR)" init \
			-backend-config="bucket=$$bucket" \
			-backend-config="key=infra/terraform.tfstate" \
			-backend-config="region=$$region" \
			-backend-config="encrypt=true" \
			-backend-config="dynamodb_table=$$table"; \
	fi

plan:
	terraform -chdir=$(TF_DIR) plan

apply:
	terraform -chdir=$(TF_DIR) apply

destroy:
	terraform -chdir=$(TF_DIR) destroy

rebuild:
	$(MAKE) destroy
	$(MAKE) apply

smoke:
	@set -euo pipefail; \
	url="$(BASE_URL)"; \
	if [ -z "$$url" ]; then url="$$(terraform -chdir="$(TF_DIR)" output -raw cloudfront_url)"; fi; \
	$(PYTHON) scripts/smoke_test.py "$$url"

load-test:
	@set -euo pipefail; \
	url="$(BASE_URL)"; \
	if [ -z "$$url" ]; then url="$$(terraform -chdir="$(TF_DIR)" output -raw cloudfront_url)"; fi; \
	BASE_URL="$$url" k6 run scripts/load_test.js
