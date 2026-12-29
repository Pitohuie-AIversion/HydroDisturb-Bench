#!/usr/bin/env bash
#SBATCH -J pulse1_smoke64
#SBATCH -p amd_9755-a8
#SBATCH -N 1
#SBATCH --ntasks-per-node=64
#SBATCH -t 00:25:00
#SBATCH -o smoke_%j.out
#SBATCH -e smoke_%j.err
#
# Run on a BSCC-A8 compute node (do NOT run COMSOL solve on login node ln301).
# Adjust #SBATCH -p / --ntasks-per-node to match available BSCC-A8 partition from sinfo.
# Usage:
#   sbatch run_smoke_bscc.sh
#   or interactive: srun -p <part> -N 1 --ntasks-per-node=64 -t 00:30:00 bash run_smoke_bscc.sh

set -euo pipefail

if [[ -n "${KIT_DIR:-}" ]]; then
    SCRIPT_DIR="${KIT_DIR}"
elif [[ -n "${SLURM_SUBMIT_DIR:-}" && -f "${SLURM_SUBMIT_DIR}/env_bscc.sh" ]]; then
    SCRIPT_DIR="${SLURM_SUBMIT_DIR}"
elif [[ -n "${SLURM_SUBMIT_DIR:-}" && -f "${SLURM_SUBMIT_DIR}/kit/env_bscc.sh" ]]; then
    SCRIPT_DIR="${SLURM_SUBMIT_DIR}/kit"
else
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi
source "${SCRIPT_DIR}/env_bscc.sh"

WORKDIR="${WORKDIR:-${SLURM_SUBMIT_DIR:-${SCRIPT_DIR}}}"
PULSE1_MPH="${PULSE1_MPH:-${WORKDIR}/pulse1.mph}"
SEGITER="${SEGITER:-5}"
NP="${NP:-${SLURM_NTASKS_PER_NODE:-${SLURM_NTASKS:-64}}}"
TMPDIR_JOB="${TMPDIR_JOB:-${WORKDIR}/tmp_smoke_${SLURM_JOB_ID:-$$}}"

mkdir -p "${TMPDIR_JOB}"
cd "${WORKDIR}"

if [[ ! -f "${PULSE1_MPH}" ]]; then
    echo "ERROR: Missing pulse1.mph at ${PULSE1_MPH}" >&2
    exit 1
fi

echo "=== SMOKE START $(date -Is) ==="
echo "NODE=$(hostname) NP=${NP} SEGITER=${SEGITER} PULSE1_MPH=${PULSE1_MPH}"
nproc
free -h || true
df -h "${WORKDIR}"

echo "=== COMPILING SmokeTestPulse1.java WITH 6.4.0.293 ==="
"${COMSOL_BIN}" compile "${SCRIPT_DIR}/SmokeTestPulse1.java"

echo "=== RUNNING SmokeTestPulse1.class ==="
"${COMSOL_BIN}" batch \
    -nosave \
    -np "${NP}" \
    -alloc scalable \
    -tmpdir "${TMPDIR_JOB}" \
    -inputfile "${SCRIPT_DIR}/SmokeTestPulse1.class" \
    "in=${PULSE1_MPH}" \
    "out=none" \
    "segiter=${SEGITER}" \
    "expect_elems=1488130"

rm -rf "${TMPDIR_JOB}"
echo "=== SMOKE DONE $(date -Is) ==="
