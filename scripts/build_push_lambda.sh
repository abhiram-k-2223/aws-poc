#!/usr/bin/env bash
# Build the Lambda container image for linux/amd64 and push it to ECR.
# Usage: scripts/build_push_lambda.sh <lambda_ecr_repo_url> <tag> <region>
set -euo pipefail

if [ "$#" -ne 3 ]; then
  echo "usage: $0 <lambda_ecr_repo_url> <tag> <region>" >&2
  exit 2
fi

repo_url="$1"
tag="$2"
region="$3"

if [ -z "$tag" ] || [ "$tag" = "latest" ]; then
  echo "refusing to build or push image with tag '$tag'; use the git commit SHA" >&2
  exit 2
fi

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "${script_dir}/.." && pwd)"
registry="${repo_url%%/*}"

container_cli="${CONTAINER_ENGINE:-}"
if [ -z "$container_cli" ]; then
  if command -v docker >/dev/null 2>&1; then
    container_cli=docker
  elif command -v podman >/dev/null 2>&1; then
    container_cli=podman
  else
    echo "neither docker nor podman found; install one or set CONTAINER_ENGINE" >&2
    exit 1
  fi
fi

aws ecr get-login-password --region "$region" \
  | "$container_cli" login --username AWS --password-stdin "$registry"

cd "$repo_root"
"$container_cli" build --platform linux/amd64 -f lambda/Dockerfile -t "${repo_url}:${tag}" lambda
"$container_cli" push "${repo_url}:${tag}"
