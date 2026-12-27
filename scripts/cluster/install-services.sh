#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
set -euo pipefail
umask 077

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
project_dir="$(cd -- "${script_dir}/../.." && pwd)"
# shellcheck source=common.sh
. "${script_dir}/common.sh"

enable_now=0
llama_dir="$(cluster_default_llama_dir)"
env_file=""
preset=""
restart_active=0

usage() {
  cat <<'USAGE'
Usage: install-services.sh [options]

Options:
  --env-file PATH    Private env file (default ~/.config/kevinbellm-cluster/standalone.env)
  --llama-dir PATH   Pinned build root (default: where install-llama-cpp.sh put it)
  --preset NAME      Model preset to use (default: the one in the env file, or else
                     the one you downloaded)
  --enable-now       Enable and start the installed user unit

Installs the inference user unit and enables systemd lingering, so it starts
with the computer without anybody signing in. The first run writes the env file
for this computer's cards. The project's own server (Machine A) is recognized
and keeps its measured two-card layout.
USAGE
}

while (($#)); do
  case "$1" in
    --env-file)
      (($# >= 2)) || cluster_die "--env-file requires a value."
      env_file="$2"
      shift 2
      ;;
    --llama-dir)
      (($# >= 2)) || cluster_die "--llama-dir requires a value."
      llama_dir="$2"
      shift 2
      ;;
    --preset)
      (($# >= 2)) || cluster_die "--preset requires a value."
      preset="$2"
      shift 2
      ;;
    --enable-now)
      enable_now=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      cluster_die "Unknown option: $1"
      ;;
  esac
done

cluster_require_ubuntu
cluster_require_non_root
cluster_require_command systemctl
cluster_require_command loginctl
linger_enabled="$(loginctl show-user "${USER}" -p Linger --value 2>/dev/null || true)"
if [[ "${linger_enabled}" != 'yes' ]]; then
  cluster_require_command sudo
fi

if systemctl --user is-active --quiet kevinbellm-llama.service; then
  restart_active=1
fi

config_dir="${HOME}/.config/kevinbellm-cluster"
unit_dir="${HOME}/.config/systemd/user"
install -d -m 700 "${config_dir}" "${HOME}/.cache/llama.cpp"
install -d -m 755 "${unit_dir}"

if [[ -z "${env_file}" ]]; then
  env_file="${config_dir}/standalone.env"
fi
model_presets=(27b-q5_k_s 27b-iq4_xs)
if [[ -n "${preset}" && " ${model_presets[*]} " != *" ${preset} "* ]]; then
  cluster_die "--preset must be one of: ${model_presets[*]}"
fi

set_env_value() {
  sed -i "s|^$1=.*|$1=$(cluster_sed_escape_replacement "$2")|" "${env_file}"
}

preset_path() {
  "${script_dir}/download-model.sh" --preset "$1" --print-path
}

if [[ ! -e "${env_file}" ]] && cluster_is_reference_host; then
  install -m 600 "${project_dir}/infra/cluster/standalone.example.env" "${env_file}"
  sed -i "s|/home/CHANGE_ME|$(cluster_sed_escape_replacement "${HOME}")|g" "${env_file}"
  cluster_info "Created safe defaults in ${env_file}."
elif [[ ! -e "${env_file}" ]]; then
  if [[ -z "${preset}" ]]; then
    for candidate in "${model_presets[@]}"; do
      if [[ -f "$(preset_path "${candidate}")" ]]; then
        preset="${candidate}"
        break
      fi
    done
  fi
  [[ -n "${preset}" ]] || cluster_die "No model found in ${HOME}/models. Run download-model.sh first."
  install -m 600 "${project_dir}/infra/cluster/auto.example.env" "${env_file}"
  cluster_info "Created settings for this computer in ${env_file}."
fi
[[ -f "${env_file}" ]] || cluster_die "Env path is not a regular file: ${env_file}"
chmod 600 "${env_file}"

[[ -d "${llama_dir}" ]] || cluster_die "Pinned llama.cpp directory not found: ${llama_dir}"
llama_dir="$(realpath -e "${llama_dir}")"
server_bin="${llama_dir}/build/bin/llama-server"
[[ -x "${server_bin}" ]] || cluster_die "Pinned build is missing llama-server; run install-llama-cpp.sh."
[[ ! -e "${llama_dir}/build/bin/ggml-rpc-server" ]] || \
  cluster_die "Pinned build still contains ggml-rpc-server; rebuild from a fresh directory with RPC disabled."
build_spec_file="${llama_dir}/KEVINBELLM_BUILD_SPEC.txt"
[[ -f "${build_spec_file}" ]] || cluster_die "Pinned build-spec file is missing: ${build_spec_file}"
required_build_specs=(
  'commit=10bf611e533d81f739128304991c5e133c6aebd8'
  'GGML_RPC=OFF'
  'LLAMA_BUILD_UI=OFF'
  'LLAMA_USE_PREBUILT_UI=OFF'
)
layout="$(cluster_env_value "${env_file}" KEVINBELLM_LAYOUT || true)"
case "${layout:-measured}" in
  measured)
    unit_template="${project_dir}/systemd/cluster/llama-server.service.in"
    required_build_specs+=(
      'CMAKE_CUDA_ARCHITECTURES=86'
      'CMAKE_C_FLAGS=-march=bdver2 -mno-lwp'
      'CMAKE_CXX_FLAGS=-march=bdver2 -mno-lwp'
      'CMAKE_EXPORT_COMPILE_COMMANDS=ON'
      'GGML_CUDA=ON'
      'GGML_CUDA_FA=ON'
      'GGML_CUDA_GRAPHS=ON'
      'GGML_NATIVE=OFF'
      'GGML_SSE42=ON'
      'GGML_AVX=ON'
      'GGML_AVX2=OFF'
      'GGML_BMI2=OFF'
      'GGML_FMA=ON'
      'GGML_F16C=ON'
    )
    [[ -z "${preset}" ]] || cluster_die \
      "--preset cannot change the measured layout; its other settings belong to one preset. Edit ${env_file} instead."
    ;;
  auto)
    unit_template="${project_dir}/systemd/cluster/llama-server-auto.service.in"
    if [[ -n "${preset}" ]]; then
      set_env_value MODEL_PRESET "${preset}"
      set_env_value MODEL_PATH "$(preset_path "${preset}")"
    fi
    # Fill in the cards once, and again when a computer without one gets one.
    # A list that names cards stays as its owner left it.
    device_list="$(cluster_env_value "${env_file}" KEVINBELLM_LLAMA_DEVICE_LIST || true)"
    if [[ "${device_list:-none}" == 'none' ]] && grep -qxF 'GGML_CUDA=ON' "${build_spec_file}"; then
      mapfile -t gpu_indexes < <(cluster_gpu_query index)
      ((${#gpu_indexes[@]})) || cluster_die "This build uses CUDA, but nvidia-smi reports no card."
      device_list=''
      for index in "${!gpu_indexes[@]}"; do
        device_list+="${device_list:+,}CUDA${index}"
      done
      set_env_value KEVINBELLM_LLAMA_CUDA_DEVICES "$(IFS=,; printf '%s' "${gpu_indexes[*]}")"
      set_env_value KEVINBELLM_LLAMA_DEVICE_LIST "${device_list}"
    fi
    ;;
  *) cluster_die "KEVINBELLM_LAYOUT must be auto or measured in ${env_file}." ;;
esac
for required_build_spec in "${required_build_specs[@]}"; do
  grep -qxF "${required_build_spec}" "${build_spec_file}" || \
    cluster_die "Build spec is missing required setting: ${required_build_spec}"
done

render_unit() {
  local template="$1"
  local destination="$2"
  local tmp_unit
  tmp_unit="$(mktemp)"
  sed \
    -e "s|@LLAMA_SERVER_BIN@|$(cluster_sed_escape_replacement "${server_bin}")|g" \
    -e "s|@STANDALONE_ENV@|$(cluster_sed_escape_replacement "${env_file}")|g" \
    "${template}" >"${tmp_unit}"
  install -m 644 "${tmp_unit}" "${destination}"
  rm -f -- "${tmp_unit}"
}

model_preset="$(cluster_env_value "${env_file}" MODEL_PRESET || true)"
model_preset="${model_preset:-27b-q5_k_s}"
model_path="$(cluster_env_value "${env_file}" MODEL_PATH || true)"
model_alias="$(cluster_env_value "${env_file}" LLAMA_MODEL_ALIAS || true)"
# The service runs one of the checksum-pinned 27B artifacts. Keeping the fallback
# explicit preserves reproducible quality A/B tests without weakening
# verification or accepting an arbitrary GGUF.
case "${model_preset}" in
  27b-q5_k_s|27b-iq4_xs) ;;
  *) cluster_die "MODEL_PRESET must be 27b-iq4_xs or 27b-q5_k_s in ${env_file}." ;;
esac
[[ "${model_path}" == /* ]] || cluster_die "MODEL_PATH must be an absolute path in ${env_file}."
[[ "${model_path}" != *CHANGE_ME* ]] || cluster_die "Replace the MODEL_PATH placeholder in ${env_file}."
[[ "${model_alias}" == 'kevinbellm-27b' ]] || \
  cluster_die "LLAMA_MODEL_ALIAS must be kevinbellm-27b in ${env_file}."
if [[ -f "${model_path}" ]]; then
  "${script_dir}/download-model.sh" --preset "${model_preset}" --output "${model_path}" --verify-only
else
  cluster_die "Model file not found: ${model_path}. Run download-model.sh --preset ${model_preset} first."
fi

render_unit "${unit_template}" \
  "${unit_dir}/kevinbellm-llama.service"
units=(kevinbellm-llama.service)

if [[ "${linger_enabled}" != 'yes' ]]; then
  sudo loginctl enable-linger "${USER}"
fi
systemctl --user daemon-reload
systemctl --user enable "${units[@]}"
if ((enable_now || restart_active)); then
  # `enable --now` does not restart a running unit after its template changes.
  systemctl --user restart "${units[@]}"
fi

cluster_info "Installed units: ${units[*]}"
