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

aws ecr get-login-password --region "$region" \
  | docker login --username AWS --password-stdin "$registry"

cd "$repo_root"
docker build --platform linux/amd64 -f lambda/Dockerfile -t "${repo_url}:${tag}" lambda
docker push "${repo_url}:${tag}"
