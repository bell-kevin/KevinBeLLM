#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later

# Shared, deliberately small helpers for the Ubuntu cluster scripts.

cluster_info() {
  printf '==> %s\n' "$*"
}

cluster_warn() {
  printf 'WARNING: %s\n' "$*" >&2
}

cluster_die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

cluster_require_command() {
  command -v "$1" >/dev/null 2>&1 || cluster_die "Required command not found: $1"
}

cluster_require_ubuntu() {
  [[ "$(uname -s)" == "Linux" ]] || cluster_die "This helper must run on Linux."
  [[ -r /etc/os-release ]] || cluster_die "Cannot identify this Linux distribution."

  # shellcheck disable=SC1091
  . /etc/os-release
  [[ "${ID:-}" == "ubuntu" ]] || cluster_die "This helper supports Ubuntu only (found ${ID:-unknown})."
}

cluster_require_non_root() {
  [[ "${EUID}" -ne 0 ]] || cluster_die "Run this helper as the target login user, not as root. It will use sudo where needed."
}

cluster_require_root() {
  [[ "${EUID}" -eq 0 ]] || cluster_die "Run this helper through sudo."
}

cluster_env_value() {
  local env_file="$1"
  local key="$2"
  local line value

  [[ -f "${env_file}" ]] || return 1
  line="$(grep -E "^[[:space:]]*${key}=" "${env_file}" | tail -n 1 || true)"
  [[ -n "${line}" ]] || return 1
  value="${line#*=}"
  value="${value%$'\r'}"

  # Support the simple quoting accepted by systemd EnvironmentFile. Deliberately
  # do not source private env files; a typo must not become shell execution.
  if [[ "${value}" == \"*\" && "${value}" == *\" ]]; then
    value="${value:1:${#value}-2}"
  elif [[ "${value}" == \'*\' && "${value}" == *\' ]]; then
    value="${value:1:${#value}-2}"
  fi
  printf '%s' "${value}"
}

cluster_sed_escape_replacement() {
  printf '%s' "$1" | sed -e 's/[\\&|]/\\&/g'
}

# The pinned llama.cpp build lives under one of these two directories. The first
# belongs to the project's own server, whose build targets its exact processor.
readonly CLUSTER_REFERENCE_LLAMA_DIR="${HOME:-/nonexistent}/.local/opt/llama.cpp-b10451-bdver2"
readonly CLUSTER_GENERIC_LLAMA_DIR="${HOME:-/nonexistent}/.local/opt/llama.cpp-b10451"

cluster_gpu_query() {
  # One line per NVIDIA card, in PCI order. Prints nothing without a working one.
  command -v nvidia-smi >/dev/null 2>&1 || return 0
  nvidia-smi --query-gpu="$1" --format=csv,noheader,nounits 2>/dev/null || true
}

# Whether this is the project's own server (FX-8370, RTX 3060 12 GB, RTX 3070),
# whose measured build, settings, and unit fit no other computer. An existing
# reference build settles it, so a driver that is down cannot change the answer.
cluster_is_reference_host() {
  [[ ! -d "${CLUSTER_REFERENCE_LLAMA_DIR}" ]] || return 0
  grep -qF 'FX(tm)-8370' /proc/cpuinfo 2>/dev/null || return 1
  [[ "$(cluster_gpu_query name)" == 'NVIDIA GeForce RTX 3060'$'\n''NVIDIA GeForce RTX 3070' ]]
}

cluster_default_llama_dir() {
  if cluster_is_reference_host; then
    printf '%s' "${CLUSTER_REFERENCE_LLAMA_DIR}"
  else
    printf '%s' "${CLUSTER_GENERIC_LLAMA_DIR}"
  fi
}
