#!/usr/bin/env bash
# Build the API image for linux/amd64 and push it to ECR with an immutable tag.
# Usage: scripts/build_push_image.sh <ecr_repo_url> <tag> <region>
set -euo pipefail

if [ "$#" -ne 3 ]; then
  echo "usage: $0 <ecr_repo_url> <tag> <region>" >&2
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
docker build --platform linux/amd64 -t "${repo_url}:${tag}" .
docker push "${repo_url}:${tag}"
