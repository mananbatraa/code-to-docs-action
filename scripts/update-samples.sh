#!/usr/bin/env bash
# Regenerate the offline sample output for the Go, Rust and Java fixtures
# (examples/sample-output-go, examples/sample-output-rust, examples/sample-output-java). Each fixture is copied
# to a scratch workspace so its module paths are relative to the package root.
#
#   scripts/update-samples.sh
set -euo pipefail
cd "$(dirname "$0")/.."
root=$(pwd)
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT

generate() { # <fixture dir> <paths> <exclude> <example dir>
  local workspace="$scratch/$(basename "$1")"
  cp -R "$1" "$workspace"
  env -u GITHUB_ACTIONS -u GITHUB_HEAD_REF -u GITHUB_REF_NAME -u GITHUB_REPOSITORY \
    GITHUB_WORKSPACE="$workspace" \
    INPUT_PATHS="$2" \
    INPUT_EXCLUDE="$3" \
    INPUT_OUTPUT_DIR=docs \
    INPUT_OFFLINE=true \
    INPUT_MODE=none \
    uv run --frozen --project "$root" code-to-docs generate
  rm -rf "$4"
  cp -R "$workspace/docs" "$4"
}

generate tests/fixtures/go_project cache "**/*_test.go" examples/sample-output-go
generate tests/fixtures/rust_project src "**/target/**" examples/sample-output-rust
generate tests/fixtures/java_project src/main/java "**/*Test.java" examples/sample-output-java
