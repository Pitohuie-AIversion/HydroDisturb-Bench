#!/usr/bin/env bash
#SBATCH -J pulse1_mpi
#SBATCH -p amd_9755-a8
#SBATCH -N 2
#SBATCH --ntasks-per-node=1
#SBATCH --cpus-per-task=32
#SBATCH -t 00:20:00
#SBATCH -o mpi_%j.out
#SBATCH -e mpi_%j.err
#
# Multi-node MPI benchmark for COMSOL 6.4.0.293 on BSCC-A8 (isolated under mpi_bench/).
# Runs ResumeStageLinux.class for MAXSTEPS=2 (t=-9.0 -> -8.95, dt=0.025) across NN nodes.
#
# Example:
#   WORKDIR=$PWD KIT_DIR=$PWD/kit NN=2 NNHOST=1 NP=32 MPI_BOOTSTRAP=slurm \
#   MPI_FABRICS=shm:ofi RUN_TAG=2n32c_slurm \
#   sbatch -p amd_9755-a8 -N 2 --ntasks-per-node=1 --cpus-per-task=32 -t 00:20:00 kit/run_mpi_bench_bscc.sh

set -euo pipefail

if [[ -n "${KIT_DIR:-}" ]]; then
    SCRIPT_DIR="${KIT_DIR}"
elif [[ -n "${SLURM_SUBMIT_DIR:-}" && -f "${SLURM_SUBMIT_DIR}/kit/env_bscc.sh" ]]; then
    SCRIPT_DIR="${SLURM_SUBMIT_DIR}/kit"
else
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi
source "${SCRIPT_DIR}/env_bscc.sh"

WORKDIR="${WORKDIR:-${SLURM_SUBMIT_DIR:-$(pwd)}}"
OUTDIR="${OUTDIR:-${WORKDIR}/outputs}"
LOGDIR="${LOGDIR:-${WORKDIR}/logs}"
NN="${NN:-${SLURM_NNODES:-2}}"
NNHOST="${NNHOST:-1}"
NP="${NP:-${SLURM_CPUS_PER_TASK:-32}}"
MPI_BOOTSTRAP="${MPI_BOOTSTRAP:-slurm}"
MPI_FABRICS="${MPI_FABRICS:-shm:ofi}"
MAXSTEPS="${MAXSTEPS:-2}"
RUN_TAG="${RUN_TAG:-${NN}n${NP}c_${MPI_BOOTSTRAP}}"
SEED_MPH="${SEED_MPH:-${HOME}/hydro_pulse1_hpc/seeds/seed_t-9.0.mph}"
TMPDIR_JOB="${TMPDIR_JOB:-${WORKDIR}/tmp_${RUN_TAG}_${SLURM_JOB_ID:-$$}}"
HOSTFILE="${TMPDIR_JOB}/mpd.hosts"
OUT_TMP="${OUTDIR}/${RUN_TAG}_${SLURM_JOB_ID:-$$}.tmp.mph"
OUT_FINAL="${OUTDIR}/${RUN_TAG}_${SLURM_JOB_ID:-$$}.mph"
BATCHLOG="${LOGDIR}/${RUN_TAG}_${SLURM_JOB_ID:-$$}.log"

mkdir -p "${OUTDIR}" "${LOGDIR}" "${TMPDIR_JOB}"
cd "${WORKDIR}"

if [[ ! -f "${SEED_MPH}" ]]; then
    echo "ERROR: Seed file not found: ${SEED_MPH}" >&2
    exit 1
fi

echo "=== MPI BENCH START $(date -Is) TAG=${RUN_TAG} ==="
echo "SLURM_JOB_ID=${SLURM_JOB_ID:-none} SLURM_JOB_NODELIST=${SLURM_JOB_NODELIST:-none}"
echo "NN=${NN} NNHOST=${NNHOST} NP=${NP} TOTAL_CORES=$((NN * NNHOST * NP))"
echo "MPI_BOOTSTRAP=${MPI_BOOTSTRAP} MPI_FABRICS=${MPI_FABRICS} MAXSTEPS=${MAXSTEPS}"
echo "WORKDIR=${WORKDIR} KIT_DIR=${SCRIPT_DIR} TMPDIR_JOB=${TMPDIR_JOB}"

scontrol show hostnames "${SLURM_JOB_NODELIST}" > "${HOSTFILE}"
echo "=== HOSTFILE (${HOSTFILE}) ==="
cat "${HOSTFILE}"

echo "=== PER-NODE RANK / CGROUP CHECK ==="
srun --ntasks="${NN}" --ntasks-per-node="${NNHOST}" bash -c \
    'echo "RANK_CHECK host=$(hostname) nproc=$(nproc) allowed=$(grep Cpus_allowed_list /proc/self/status | awk "{print \$2}") mem_avail_gb=$(awk \"/MemAvailable/{printf \\\"%.1f\\\", \$2/1048576}\" /proc/meminfo)"' || true

echo "=== INFINIBAND / FABRIC INFO ==="
ibstat 2>/dev/null | grep -E "CA '|State:|Rate:|Link layer" || echo "ibstat unavailable"

if [[ ! -f "${SCRIPT_DIR}/ResumeStageLinux.class" ]]; then
    echo "=== COMPILING ResumeStageLinux.java INTO ISOLATED KIT ==="
    "${COMSOL_BIN}" compile "${SCRIPT_DIR}/ResumeStageLinux.java"
fi

EXTRA_MPI_ARGS=()
if [[ "${MPI_BOOTSTRAP}" == "slurm" ]]; then
    EXTRA_MPI_ARGS=(-mpibootstrap slurm)
elif [[ "${MPI_BOOTSTRAP}" == "ssh" ]]; then
    EXTRA_MPI_ARGS=(-mpibootstrap ssh -f "${HOSTFILE}")
else
    echo "ERROR: Unsupported MPI_BOOTSTRAP=${MPI_BOOTSTRAP} (expected slurm or ssh)" >&2
    exit 1
fi

rm -f "${OUT_TMP}"
echo "=== LAUNCHING COMSOL MULTI-NODE MPI $(date -Is) ==="
set -x
"${COMSOL_BIN}" \
    -nn "${NN}" \
    -nnhost "${NNHOST}" \
    -np "${NP}" \
    "${EXTRA_MPI_ARGS[@]}" \
    -mpifabrics "${MPI_FABRICS}" \
    -mpmode throughput \
    -alloc scalable \
    -clusterstorage all \
    batch \
    -nosave \
    -tmpdir "${TMPDIR_JOB}" \
    -batchlog "${BATCHLOG}" \
    -inputfile "${SCRIPT_DIR}/ResumeStageLinux.class" \
    "in=${SEED_MPH}" \
    "out=${OUT_TMP}" \
    "tstart=-9.0" \
    "tend=-8.95" \
    "dt=0.025" \
    "maxsteps=${MAXSTEPS}" \
    "dropseed=true" \
    "nextseed=none" \
    "expect_elems=1488130" \
    "sol=sol3"
set +x

mv -f "${OUT_TMP}" "${OUT_FINAL}"
rm -rf "${TMPDIR_JOB}"
echo "=== MPI BENCH DONE $(date -Is) -> ${OUT_FINAL} ==="
ls -lh "${OUT_FINAL}" "${BATCHLOG}"
