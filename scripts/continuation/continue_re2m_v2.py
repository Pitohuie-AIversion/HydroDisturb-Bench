#!/usr/bin/env python3
"""
Decoupled Solo Continuation Launcher (v2) for re2m_mesh1_pilot (t=2.944s -> 12.0s)
===================================================================================
- Seeds from verified standalone checkpoint re2m_checkpoint_t2948.mph (4.61 GB)
- Enables `-autosave on` so recovery savepoints remain intact across reboots
- Sized for 1-socket / 16-vCPU / 32 GB RAM host: `-np 12`, `-Xms2g -Xmx6g`
- Decoupled via WMI Win32_Process.Create to survive IDE boundaries
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

COMSOL_DIR = Path(r"D:\Program Files\COMSOL\COMSOL64\Multiphysics")
COMSOL_BATCH = COMSOL_DIR / "bin" / "win64" / "comsolbatch.exe"
JAVAC = COMSOL_DIR / "java" / "win64" / "jre" / "bin" / "javac.exe"

SRC_JAVA = Path(r"E:\codex_comsol_takeover\20261113\cpu_fill\continuation_re2m\Re2mContinueNative.java")
CHECKPOINT_MPH = Path(r"E:\codex_comsol_takeover\20261113\cpu_fill\safeguard_re2m_t2948\re2m_checkpoint_t2948.mph")
SAFEGUARD_SUMMARY = Path(r"E:\codex_comsol_takeover\20261113\cpu_fill\safeguard_re2m_t2948\safeguard-summary.json")

CONT_DIR = Path(r"E:\codex_comsol_takeover\20261113\cpu_fill\continuation_re2m_v2")
OUT_DIR = Path(r"E:\codex_comsol_takeover\20261113\cpu_fill\results\re2m_mesh1_pilot\B2_rtol5e4_max005_continued_v2")
OUT_MPH = OUT_DIR / "re2m_continued.mph"
SCRATCH_DIR = Path(r"E:\codex_comsol_takeover\20261113\cpu_fill\scratch\re2m_mesh1_pilot_continuation_v2")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def launch_decoupled_job(command_line: str) -> int:
    escaped_cmd = command_line.replace("'", "''")
    wmi_ps = (
        "$wmi = [wmiclass]'Win32_Process'; "
        f"$res = $wmi.Create('{escaped_cmd}'); "
        "if ($res.ReturnValue -ne 0) { exit $res.ReturnValue }; "
        "$res.ProcessId"
    )
    return int(subprocess.check_output(["powershell", "-NoProfile", "-Command", wmi_ps]).decode().strip())


def write_ini(ini_path: Path, scratch: Path) -> None:
    content = f"""# Solo host-adapted continuation settings for re2m B2 solver (-Xms2g -Xmx6g)
batch
-startup
{COMSOL_DIR}\\plugins\\org.eclipse.equinox.launcher_1.7.0.v20250519-0528.jar
--launcher.library
{COMSOL_DIR}\\bin\\win64
-vm
{COMSOL_DIR}\\java\\win64\\jre\\bin\\server\\jvm.dll
-vmargs
-Djdk.lang.Process.allowAmbiguousCommands=false
-Declipse.product=com.comsol.util.product
-Dosgi.bundles=org.eclipse.update.configurator@1:start,org.eclipse.equinox.common@2:start,org.apache.felix.scr@1:start,org.eclipse.equinox.event@3:start,org.eclipse.core.runtime@start
-Dosgi.bundles.defaultStartLevel=4
-Dosgi.startLevel=6
-Dosgi.clean=true
-Dorg.osgi.service.log.admin.loglevel=INFO
-Dosgi.locking=none
-Dosgi.configuration.area={(scratch / "osgi_config").as_posix()}/comsol_@process.id
-Dosgi.instance.area={(scratch / "osgi_workspace").as_posix()}/comsol_@process.id
-Dosgi.checkConfiguration=true
-Djava.io.tmpdir={(scratch / "tmp").as_posix()}
-Dcs.logoutput=file
-Dcs.logfileprefix=batch
-Dcs.uniqueworkspace=on
-Dcs.processuid=@process.id
-Xss4m
-Xms2g
-Xmx6g
-XX:+UseG1GC
-XX:MaxMetaspaceSize=1g
-Dlog4j2.formatMsgNoLookups=true
-Djavax.net.ssl.trustStoreType=Windows-ROOT
-Dcs.prefsdir={(scratch / "prefs").as_posix()}
"""
    ini_path.write_text(content, encoding="utf-8")


def main() -> int:
    if not CHECKPOINT_MPH.is_file():
        raise FileNotFoundError(f"Missing checkpoint: {CHECKPOINT_MPH}")
    safeguard = json.loads(SAFEGUARD_SUMMARY.read_text(encoding="utf-8"))
    t_start = str(safeguard["recovered_time_s"])
    np_threads = 12

    CONT_DIR.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for sub in ["tmp", "prefs", "recoveries", "osgi_config", "osgi_workspace"]:
        (SCRATCH_DIR / sub).mkdir(parents=True, exist_ok=True)

    # Compile fresh class + inner Tags class into CONT_DIR
    java_dst = CONT_DIR / "Re2mContinueNative.java"
    shutil.copy2(SRC_JAVA, java_dst)
    comp = subprocess.run(
        [str(JAVAC), "-proc:none", "-encoding", "UTF-8", "-cp", str(COMSOL_DIR / "plugins" / "*"), str(java_dst)],
        capture_output=True, text=True, check=False,
    )
    (CONT_DIR / "compile.log").write_text(comp.stdout + "\n" + comp.stderr, encoding="utf-8")
    if comp.returncode != 0:
        raise RuntimeError(f"javac failed:\n{comp.stderr}")
    class_file = CONT_DIR / "Re2mContinueNative.class"
    tags_file = CONT_DIR / "Re2mContinueNative$Tags.class"
    if not (class_file.is_file() and tags_file.is_file()):
        raise RuntimeError("Missing compiled class or Tags inner class!")

    ini_path = CONT_DIR / "re2m_continue_v2.ini"
    write_ini(ini_path, SCRATCH_DIR)

    solver_log = OUT_DIR / "comsolbatch.log"
    batch_cmd = [
        str(COMSOL_BATCH),
        "-nosave",
        "-comsolinifile", str(ini_path),
        "-tmpdir", str(SCRATCH_DIR / "tmp"),
        "-recoverydir", str(SCRATCH_DIR / "recoveries"),
        "-autosave", "on",
        "-np", str(np_threads),
        "-numasets", "1",
        "-numafirst", "0",
        "-mpmode", "throughput",
        "-alloc", "scalable",
        "-blas", "mkl",
        "-inputfile", str(class_file),
        "extend",
        str(CHECKPOINT_MPH),
        str(OUT_MPH),
        t_start,
        "12.0",
        "0.008",
        "0.0005",
        "0.05",
        "0.01",
    ]

    runner_py = CONT_DIR / "runner_decoupled_v2.py"
    runner_py.write_text(
        f"""import json, os, subprocess
from datetime import datetime, timezone

log_path = r"{solver_log}"
cmd = {batch_cmd!r}
os.environ["TEMP"] = r"{SCRATCH_DIR / 'tmp'}"
os.environ["TMP"] = r"{SCRATCH_DIR / 'tmp'}"
os.environ["OMP_NUM_THREADS"] = "{np_threads}"
os.environ["MKL_NUM_THREADS"] = "{np_threads}"

with open(log_path, "a", encoding="utf-8", buffering=1) as log:
    log.write(f"\\n[{{datetime.now(timezone.utc).isoformat()}}] Starting solo decoupled continuation v2 (np={np_threads}, autosave=on) runner PID={{os.getpid()}}\\n")
    log.flush()
    proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, shell=False)
    with open(r"{CONT_DIR / 'solver_pid.json'}", "w", encoding="utf-8") as pf:
        json.dump({{"runner_pid": os.getpid(), "solver_pid": proc.pid, "started_utc": datetime.now(timezone.utc).isoformat()}}, pf, indent=2)
    rc = proc.wait()
    log.write(f"\\n[{{datetime.now(timezone.utc).isoformat()}}] Solver exited with code {{rc}}\\n")
""",
        encoding="utf-8",
    )

    pid = launch_decoupled_job(f'"{sys.executable}" "{runner_py}"')
    meta = {
        "job_id": "re2m_mesh1_pilot_v2",
        "launched_utc": now_iso(),
        "runner_pid": pid,
        "checkpoint_seed": str(CHECKPOINT_MPH),
        "checkpoint_bytes": safeguard["standalone_checkpoint_bytes"],
        "checkpoint_sha256": safeguard["standalone_checkpoint_sha256"],
        "output_mph": str(OUT_MPH),
        "solver_log": str(solver_log),
        "scratch_dir": str(SCRATCH_DIR),
        "autosave": "on",
        "threads": np_threads,
        "memory_budget": "-Xms2g -Xmx6g",
        "command_args": batch_cmd,
    }
    (CONT_DIR / "launch_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"[{now_iso()}] Launched decoupled re2m v2 runner PID={pid}, autosave=on, np={np_threads}")
    return pid


if __name__ == "__main__":
    main()
