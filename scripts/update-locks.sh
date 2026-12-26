#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Each requirements*.in lists the packages a service asks for. This script turns
# it into a requirements*.txt that pins every package, with hashes. Dependabot
# reads the command at the top of each requirements*.txt to rebuild it the same
# way, so run uv from inside the service's directory with short file names.
#
# Add --upgrade to also move the packages that other packages bring in.
set -euo pipefail

project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"

if ! command -v uv >/dev/null 2>&1; then
  echo "uv is required to regenerate dependency locks." >&2
  exit 1
fi

lock() {
  local service="$1"
  local name="$2"
  local python_version="$3"
  shift 3
  (
    cd -- "${project_dir}/services/${service}"
    uv pip compile "${name}.in" \
      --python-version "${python_version}" \
      --python-platform x86_64-manylinux_2_36 \
      --generate-hashes \
      --output-file "${name}.txt" \
      "$@" >/dev/null
  )
}

lock assistant-web requirements 3.13 "$@"
lock assistant-web requirements-dev 3.13 "$@"
lock live-tools requirements 3.12 "$@"

echo "Dependency locks regenerated with hashes."
