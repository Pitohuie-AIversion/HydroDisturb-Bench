#!/usr/bin/env bash
# BSCC-A8 environment setup and read-only cluster diagnostics for COMSOL 6.4.0.293
set -euo pipefail

export COMSOL_ROOT="${COMSOL_ROOT:-/publicfs01/fs1-a8/home/a8s002494/software-a8s002494/install/comsol64/multiphysics}"
export COMSOL_BIN="${COMSOL_BIN:-${COMSOL_ROOT}/bin/comsol}"

# Clean inherited Hydra/MPI launcher variables (matches BSCC-A8 reference sub.sh)
unset HYDRA_LAUNCHER_EXTRA_ARGS
unset HYDRA_BOOTSTRAP
unset I_MPI_HYDRA_BOOTSTRAP_EXEC_EXTRA_ARGS
unset I_MPI_HYDRA_BOOTSTRAP

if [[ ! -x "${COMSOL_BIN}" ]]; then
    echo "ERROR: COMSOL binary not found or not executable: ${COMSOL_BIN}" >&2
    exit 1
fi

echo "=== COMSOL ENVIRONMENT ==="
echo "HOST=$(hostname)"
echo "COMSOL_ROOT=${COMSOL_ROOT}"
echo "COMSOL_BIN=${COMSOL_BIN}"
if [[ -f "${COMSOL_ROOT}/readme.txt" ]]; then
    head -n 5 "${COMSOL_ROOT}/readme.txt"
fi

echo "=== DISK / STORAGE ==="
df -h . "${HOME}" "${COMSOL_ROOT}" 2>/dev/null || df -h
if command -v lfs >/dev/null 2>&1; then
    echo "--- Lustre quota ---"
    lfs quota -hu "${USER}" . 2>/dev/null || true
elif command -v quota >/dev/null 2>&1; then
    echo "--- User quota ---"
    quota -vs 2>/dev/null || true
fi

echo "=== SLURM PARTITIONS & QUEUE ==="
if command -v sinfo >/dev/null 2>&1; then
    sinfo -o "%P %a %l %D %c %m %t" || sinfo
else
    echo "sinfo not available in this shell"
fi
if command -v squeue >/dev/null 2>&1; then
    squeue -u "${USER}" || true
fi
