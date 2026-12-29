#!/usr/bin/env bash
#SBATCH -J pulse1_chain64
#SBATCH -p amd_9755-a8
#SBATCH -N 1
#SBATCH --ntasks-per-node=64
#SBATCH -t 48:00:00
#SBATCH -o chain_%j.out
#SBATCH -e chain_%j.err
#
# Sequential BSCC-A8 stage runner for job a6f0ae0b7cf249f5ae6e85c2440e3a6f (Stages 8..41).
# Supports two modes:
#   MODE=check  -> runs a 2-step continuity & speed check (-9.0 -> -8.95, dt=0.025) on SEED_MPH
#   MODE=chain  -> runs START_STAGE..END_STAGE (default 8..41), saving stage_XX.mph atomically
#                  with dropseed=true (~17.8 GiB/stage) and chaining via slim ~0.35 GiB nextseed.
#
# Example usage:
#   MODE=check SEED_MPH=./seed_t-9.0.mph sbatch run_stage_chain_bscc.sh
#   MODE=chain START_STAGE=8 END_STAGE=10 SEED_MPH=./seed_t-9.0.mph sbatch run_stage_chain_bscc.sh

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

MODE="${MODE:-check}"
START_STAGE="${START_STAGE:-8}"
END_STAGE="${END_STAGE:-41}"
DT="${DT:-0.025}"
WORKDIR="${WORKDIR:-${SLURM_SUBMIT_DIR:-${SCRIPT_DIR}}}"
OUTDIR="${OUTDIR:-${WORKDIR}/outputs}"
SEED_DIR="${SEED_DIR:-${WORKDIR}/seeds}"
LOGDIR="${LOGDIR:-${WORKDIR}/logs}"
SEED_MPH="${SEED_MPH:-${SEED_DIR}/seed_t-9.0.mph}"
NP="${NP:-${SLURM_NTASKS_PER_NODE:-${SLURM_NTASKS:-64}}}"
MIN_FREE_GB="${MIN_FREE_GB:-40}"
TMPDIR_JOB="${TMPDIR_JOB:-${WORKDIR}/tmp_chain_${SLURM_JOB_ID:-$$}}"

mkdir -p "${OUTDIR}" "${SEED_DIR}" "${LOGDIR}" "${TMPDIR_JOB}"
cd "${WORKDIR}"

if [[ ! -f "${SEED_MPH}" ]]; then
    echo "ERROR: Seed file not found: ${SEED_MPH}" >&2
    exit 1
fi

echo "=== CHAIN START $(date -Is) MODE=${MODE} NODE=$(hostname) NP=${NP} ==="
free -h || true
df -h "${WORKDIR}" "${OUTDIR}"

echo "=== COMPILING ResumeStageLinux.java WITH 6.4.0.293 ==="
"${COMSOL_BIN}" compile "${SCRIPT_DIR}/ResumeStageLinux.java"

stage_times() {
    local s="$1"
    python3 -c "s=int('${s}'); t0=-30.0+3.5*(s-2); t1=t0+3.5; print(f'{t0:.1f} {t1:.1f}')"
}

check_disk_space() {
    local avail_gb
    avail_gb=$(df -BG --output=avail "${OUTDIR}" | tail -n 1 | tr -dc '0-9')
    echo "Disk free on ${OUTDIR}: ${avail_gb} GiB (min required: ${MIN_FREE_GB} GiB)"
    if [[ -n "${avail_gb}" && "${avail_gb}" -lt "${MIN_FREE_GB}" ]]; then
        echo "ERROR: Free disk space (${avail_gb} GiB) below threshold (${MIN_FREE_GB} GiB); halting." >&2
        exit 2
    fi
}

if [[ "${MODE}" == "check" ]]; then
    check_disk_space
    OUT_TMP="${OUTDIR}/check_stage08_2step.tmp.mph"
    OUT_FINAL="${OUTDIR}/check_stage08_2step.mph"
    rm -f "${OUT_TMP}"
    echo "=== RUNNING 2-STEP CONTINUITY CHECK (-9.0 -> -8.95, dt=${DT}) ==="
    "${COMSOL_BIN}" batch \
        -nosave \
        -np "${NP}" \
        -alloc scalable \
        -tmpdir "${TMPDIR_JOB}" \
        -batchlog "${LOGDIR}/check_stage08_2step.log" \
        -inputfile "${SCRIPT_DIR}/ResumeStageLinux.class" \
        "in=${SEED_MPH}" \
        "out=${OUT_TMP}" \
        "tstart=-9.0" \
        "tend=-8.95" \
        "dt=${DT}" \
        "maxsteps=2" \
        "dropseed=true" \
        "nextseed=none" \
        "expect_elems=1488130" \
        "sol=sol3"
    mv -f "${OUT_TMP}" "${OUT_FINAL}"
    rm -rf "${TMPDIR_JOB}"
    echo "=== 2-STEP CHECK DONE $(date -Is) -> ${OUT_FINAL} ==="
    exit 0
fi

if [[ "${MODE}" != "chain" ]]; then
    echo "ERROR: Unknown MODE=${MODE} (expected check or chain)" >&2
    exit 1
fi

CURR_SEED="${SEED_MPH}"
for (( s=START_STAGE; s<=END_STAGE; s++ )); do
    read -r TSTART TEND <<< "$(stage_times "${s}")"
    PAD=$(printf "%02d" "${s}")
    STAGE_FINAL="${OUTDIR}/stage_${PAD}.mph"
    STAGE_TMP="${OUTDIR}/stage_${PAD}.tmp.mph"
    NEXT_SEED_FINAL="${SEED_DIR}/seed_stage${PAD}_t${TEND}.mph"
    NEXT_SEED_TMP="${SEED_DIR}/seed_stage${PAD}_t${TEND}.tmp.mph"
    STAGE_LOG="${LOGDIR}/stage_${PAD}.log"

    if [[ -f "${STAGE_FINAL}" && -f "${NEXT_SEED_FINAL}" ]]; then
        echo "=== SKIP stage ${PAD} (already committed: ${STAGE_FINAL}) ==="
        CURR_SEED="${NEXT_SEED_FINAL}"
        continue
    fi

    check_disk_space
    rm -f "${STAGE_TMP}" "${NEXT_SEED_TMP}"

    echo "=== START stage ${PAD}: t=[${TSTART}, ${TEND}] dt=${DT} $(date -Is) ==="
    echo "  in=${CURR_SEED}"
    echo "  out=${STAGE_FINAL}"
    echo "  nextseed=${NEXT_SEED_FINAL}"

    "${COMSOL_BIN}" batch \
        -nosave \
        -np "${NP}" \
        -alloc scalable \
        -tmpdir "${TMPDIR_JOB}" \
        -batchlog "${STAGE_LOG}" \
        -inputfile "${SCRIPT_DIR}/ResumeStageLinux.class" \
        "in=${CURR_SEED}" \
        "out=${STAGE_TMP}" \
        "tstart=${TSTART}" \
        "tend=${TEND}" \
        "dt=${DT}" \
        "dropseed=true" \
        "nextseed=${NEXT_SEED_TMP}" \
        "expect_elems=1488130" \
        "sol=sol3"

    mv -f "${STAGE_TMP}" "${STAGE_FINAL}"
    mv -f "${NEXT_SEED_TMP}" "${NEXT_SEED_FINAL}"
    CURR_SEED="${NEXT_SEED_FINAL}"
    echo "=== COMMITTED stage ${PAD} $(date -Is) ==="
done

rm -rf "${TMPDIR_JOB}"
echo "=== CHAIN COMPLETE $(date -Is) ==="
