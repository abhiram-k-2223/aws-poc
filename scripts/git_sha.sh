#!/usr/bin/env bash
# Prints {"sha":"<full git commit sha>"} for Terraform's external data source.
set -euo pipefail

if ! command -v git >/dev/null 2>&1; then
  echo "git is required to resolve the image tag" >&2
  exit 1
fi

if ! sha="$(git rev-parse --verify HEAD 2>/dev/null)"; then
  echo "cannot resolve git HEAD; initialize git and make a commit before terraform apply" >&2
  exit 1
fi

printf '{"sha":"%s"}\n' "$sha"
