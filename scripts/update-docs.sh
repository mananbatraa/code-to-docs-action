#!/usr/bin/env bash
# Regenerate this repository's own API reference (docs/api) the way CI checks it:
# offline (docstrings only), with source links pointing at main.
#
#   scripts/update-docs.sh          # rewrite docs/api
#   scripts/update-docs.sh --check  # exit 1 if docs/api is stale (what CI runs)
set -euo pipefail
cd "$(dirname "$0")/.."

mode=none
if [[ "${1:-}" == "--check" ]]; then
  mode=check
fi

env -u GITHUB_ACTIONS -u GITHUB_HEAD_REF -u GITHUB_REF_NAME \
  GITHUB_REPOSITORY=mananbatraa/code-to-docs-action \
  INPUT_BASE_BRANCH=main \
  INPUT_PATHS=src \
  INPUT_OFFLINE=true \
  INPUT_MODE="$mode" \
  uv run --frozen code-to-docs generate
