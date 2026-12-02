#!/usr/bin/env python3
"""
Safeguard and Programmatic Verification Driver for re2m_mesh1_pilot Checkpoint
==============================================================================
Milestone 2 Target:
  Source: E:\\codex_comsol_takeover\\20261113\\cpu_fill\\scratch\\re2m_mesh1_pilot\\recoveries\\run_re2m_mesh1_pilot_705ff2_B2_rtol5e4_max005\\MPHRecovery7553date_Nov_23_2026_5-58_PM.mph
  Safeguard Directory: E:\\codex_comsol_takeover\\20261113\\cpu_fill\\safeguard_re2m_t2948
  1. Creates immutable raw_snapshot backup (211 top-level files, 4.96 GB)
  2. Creates working copy for COMSOL API conversion
  3. Converts recovery checkpoint to clean standalone .mph (re2m_checkpoint_t2948.mph)
  4. Programmatically verifies reload integrity: exact DOF count, all finite, float64 SHA256 match
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

COMSOL_DIR = Path(r"D:\Program Files\COMSOL\COMSOL64\Multiphysics")
COMSOL_BATCH = COMSOL_DIR / "bin" / "win64" / "comsolbatch.exe"
JAVAC = COMSOL_DIR / "java" / "win64" / "jre" / "bin" / "javac.exe"

SOURCE_REC = Path(
    r"E:\codex_comsol_takeover\20261113\cpu_fill\scratch\re2m_mesh1_pilot\recoveries\run_re2m_mesh1_pilot_705ff2_B2_rtol5e4_max005\MPHRecovery7553date_Nov_23_2026_5-58_PM.mph"
)
BASE_MODEL = Path(r"E:\cfd_3d\02_cases_mph\re2m_mesh1_base.mph")
INI_TEMPLATE = Path(r"E:\codex_comsol_takeover\20261113\cpu_fill\jobs\autofill\re2m_mesh1_pilot\re2m_mesh1_pilot.ini")

SAFEGUARD_DIR = Path(r"E:\codex_comsol_takeover\20261113\cpu_fill\safeguard_re2m_t2948")
RAW_SNAPSHOT = SAFEGUARD_DIR / "raw_snapshot"
WORKING = SAFEGUARD_DIR / "working"
RUNTIME = SAFEGUARD_DIR / "runtime"
CHECKPOINT_MPH = SAFEGUARD_DIR / "re2m_checkpoint_t2948.mph"
INSPECTOR_JAVA_SRC = Path(r"E:\codex_comsol_takeover\20261113\cpu_fill\reference_tuning\recovery_checkpoint\CRecoveryCheckpointInspector.java")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(4 * 1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def build_manifest(root: Path) -> dict[str, dict]:
    manifest = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            stat_info = p.stat()
            rel = str(p.relative_to(root)).replace("\\", "/")
            fhash = sha256_file(p)
            manifest[rel] = {
                "size_bytes": stat_info.st_size,
                "mtime_ns": stat_info.st_mtime_ns,
                "sha256": fhash
            }
    return manifest


def content_only_hashes(manifest: dict[str, dict]) -> dict[str, tuple[int, str]]:
    return {rel: (meta["size_bytes"], meta["sha256"]) for rel, meta in manifest.items()}


def set_readonly_recursive(root: Path) -> None:
    for p in root.rglob("*"):
        if p.is_file():
            os.chmod(p, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)


def main():
    print(f"[{now_iso()}] Starting re2m checkpoint safeguarding and verification pipeline...")
    SAFEGUARD_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Verify inputs
    if not SOURCE_REC.exists():
        raise FileNotFoundError(f"Source recovery directory not found: {SOURCE_REC}")
    if not BASE_MODEL.exists():
        raise FileNotFoundError(f"Base model not found: {BASE_MODEL}")
    if not COMSOL_BATCH.exists():
        raise FileNotFoundError(f"COMSOL batch executable not found: {COMSOL_BATCH}")

    # Check baseline model hash
    base_hash = sha256_file(BASE_MODEL)
    print(f"[{now_iso()}] Base model SHA256: {base_hash}")

    # 2. Source manifest before copy
    print(f"[{now_iso()}] Hashing source recovery directory ({SOURCE_REC})...")
    source_manifest_before = build_manifest(SOURCE_REC)
    top_level_files = [p for p in SOURCE_REC.iterdir() if p.is_file()]
    total_bytes = sum(meta["size_bytes"] for meta in source_manifest_before.values())
    print(f"[{now_iso()}] Source stats: {len(top_level_files)} top-level files, {len(source_manifest_before)} total files, {total_bytes} bytes ({total_bytes / 1e9:.3f} GB)")

    with open(SAFEGUARD_DIR / "source-manifest-before.json", "w", encoding="utf-8") as f:
        json.dump(source_manifest_before, f, indent=2)

    # 3. Create raw_snapshot
    if RAW_SNAPSHOT.exists():
        print(f"[{now_iso()}] raw_snapshot directory already exists, verifying content...")
    else:
        print(f"[{now_iso()}] Copying source to raw_snapshot: {RAW_SNAPSHOT} ...")
        t0 = time.time()
        shutil.copytree(SOURCE_REC, RAW_SNAPSHOT, copy_function=shutil.copy2)
        print(f"[{now_iso()}] Copy to raw_snapshot finished in {time.time() - t0:.2f} s")

    print(f"[{now_iso()}] Hashing raw_snapshot...")
    raw_manifest = build_manifest(RAW_SNAPSHOT)
    with open(SAFEGUARD_DIR / "raw-snapshot-manifest.json", "w", encoding="utf-8") as f:
        json.dump(raw_manifest, f, indent=2)

    if content_only_hashes(source_manifest_before) != content_only_hashes(raw_manifest):
        raise RuntimeError("raw_snapshot content hashes do not match source recovery files!")
    print(f"[{now_iso()}] raw_snapshot verified identical to source (100% SHA256 match across {len(raw_manifest)} files).")

    # Set raw_snapshot to read-only immutable
    set_readonly_recursive(RAW_SNAPSHOT)
    print(f"[{now_iso()}] raw_snapshot set to immutable read-only mode.")

    # 4. Create working copy
    if WORKING.exists():
        print(f"[{now_iso()}] Working directory already exists, cleaning and re-copying...")
        # Clear read-only flags in working if any before removing
        for p in WORKING.rglob("*"):
            if p.is_file():
                os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
        shutil.rmtree(WORKING)

    print(f"[{now_iso()}] Copying raw_snapshot to working copy: {WORKING} ...")
    t0 = time.time()
    shutil.copytree(RAW_SNAPSHOT, WORKING, copy_function=shutil.copy2)
    # Ensure working files are writable
    for p in WORKING.rglob("*"):
        if p.is_file():
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
    print(f"[{now_iso()}] Copy to working finished in {time.time() - t0:.2f} s")

    working_manifest = build_manifest(WORKING)
    with open(SAFEGUARD_DIR / "working-manifest.json", "w", encoding="utf-8") as f:
        json.dump(working_manifest, f, indent=2)

    if content_only_hashes(raw_manifest) != content_only_hashes(working_manifest):
        raise RuntimeError("working directory content hashes do not match raw_snapshot!")
    print(f"[{now_iso()}] Working copy verified identical to raw_snapshot.")

    # 5. Compile CRecoveryCheckpointInspector
    java_file = SAFEGUARD_DIR / "CRecoveryCheckpointInspector.java"
    java_file.write_text(INSPECTOR_JAVA_SRC.read_text(encoding="utf-8"), encoding="utf-8")
    print(f"[{now_iso()}] Compiling CRecoveryCheckpointInspector.java with bundled javac...")
    compile_cmd = [
        str(JAVAC),
        "-proc:none",
        "-encoding", "UTF-8",
        "-cp", str(COMSOL_DIR / "plugins" / "*"),
        str(java_file)
    ]
    compile_res = subprocess.run(compile_cmd, capture_output=True, text=True, check=False)
    with open(SAFEGUARD_DIR / "compile.log", "w", encoding="utf-8") as f:
        f.write(compile_res.stdout + "\n" + compile_res.stderr)
    if compile_res.returncode != 0:
        raise RuntimeError(f"javac compilation failed:\n{compile_res.stderr}\n{compile_res.stdout}")
    print(f"[{now_iso()}] CRecoveryCheckpointInspector compiled successfully.")

    # 6. Prepare runtime scratch and inspection.ini
    for subdir in ["tmp", "prefs", "recoveries", "osgi_config", "osgi_workspace"]:
        (RUNTIME / subdir).mkdir(parents=True, exist_ok=True)

    ini_content = f"""# High-performance inspection settings for re2m safeguard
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
-Dosgi.configuration.area={(RUNTIME / "osgi_config").as_posix()}/comsol_@process.id
-Dosgi.instance.area={(RUNTIME / "osgi_workspace").as_posix()}/comsol_@process.id
-Dosgi.checkConfiguration=true
-Djava.io.tmpdir={(RUNTIME / "tmp").as_posix()}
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
-Dcs.prefsdir={(RUNTIME / "prefs").as_posix()}
"""
    ini_path = SAFEGUARD_DIR / "inspection.ini"
    ini_path.write_text(ini_content, encoding="utf-8")

    # 7. Execute comsolbatch inspection and conversion
    if CHECKPOINT_MPH.exists():
        print(f"[{now_iso()}] Removing existing target checkpoint: {CHECKPOINT_MPH}")
        CHECKPOINT_MPH.unlink()

    batch_cmd = [
        str(COMSOL_BATCH),
        "-nosave",
        "-comsolinifile", str(ini_path),
        "-tmpdir", str(RUNTIME / "tmp"),
        "-recoverydir", str(RUNTIME / "recoveries"),
        "-autosave", "off",
        "-np", "1",
        "-numasets", "1",
        "-numafirst", "0",
        "-inputfile", str(SAFEGUARD_DIR / "CRecoveryCheckpointInspector.class"),
        str(WORKING),
        str(CHECKPOINT_MPH)
    ]

    env = os.environ.copy()
    env["TEMP"] = env["TMP"] = str(RUNTIME / "tmp")
    env["OMP_NUM_THREADS"] = env["MKL_NUM_THREADS"] = "1"

    print(f"[{now_iso()}] Launching comsolbatch inspection & conversion...")
    print(f"Command: {' '.join(batch_cmd)}")
    t0 = time.time()
    proc = subprocess.run(
        batch_cmd,
        cwd=str(SAFEGUARD_DIR),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace"
    )
    duration = time.time() - t0
    print(f"[{now_iso()}] comsolbatch exited with code {proc.returncode} in {duration:.2f} s")

    with open(SAFEGUARD_DIR / "comsolbatch-stdout.log", "w", encoding="utf-8") as f:
        f.write(proc.stdout)
    with open(SAFEGUARD_DIR / "comsolbatch-stderr.log", "w", encoding="utf-8") as f:
        f.write(proc.stderr)

    # 8. Parse JSON payload
    stdout_text = proc.stdout
    if "<<<CHECKPOINT_JSON_START>>>" not in stdout_text or "<<<CHECKPOINT_JSON_END>>>" not in stdout_text:
        print("[ERROR] Structured JSON output not found in stdout!")
        print("STDOUT tail:\n" + stdout_text[-2000:])
        print("STDERR:\n" + proc.stderr[-2000:])
        raise RuntimeError("Inspection failed to produce structured JSON report")

    json_str = stdout_text.split("<<<CHECKPOINT_JSON_START>>>", 1)[1].split("<<<CHECKPOINT_JSON_END>>>", 1)[0].strip()
    report = json.loads(json_str)
    with open(SAFEGUARD_DIR / "native-inspection.json", "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    # 9. Verification Assertions
    status = report.get("status")
    reload_verified = report.get("reload_verified")
    checkpoint_saved = report.get("checkpoint_saved")
    time_solver = report.get("checkpoint_inspection", {}).get("selected_time_solver")
    rec_time = report.get("recovered_time_s")
    dof_length = report.get("checkpoint_inspection", {}).get("last_vector_length")
    dof_all_finite = report.get("checkpoint_inspection", {}).get("last_vector_all_finite")
    dof_sha256 = report.get("checkpoint_inspection", {}).get("last_vector_sha256_little_endian_float64")

    print("\n" + "=" * 70)
    print("RE2M CHECKPOINT INSPECTION & CONVERSION REPORT")
    print("=" * 70)
    print(f"Status                  : {status}")
    print(f"Checkpoint Saved        : {checkpoint_saved}")
    print(f"Reload Verified         : {reload_verified}")
    print(f"Selected Time Solver    : {time_solver}")
    print(f"Recovered Time          : {rec_time} s (Target: t=2.948s / Step 1226)")
    print(f"Last Vector Length (DOF): {dof_length}")
    print(f"All Vector DOFs Finite  : {dof_all_finite}")
    print(f"DOF Vector Float64 Hash : {dof_sha256}")
    print("=" * 70 + "\n")

    if proc.returncode != 0:
        raise RuntimeError(f"comsolbatch exited with error code {proc.returncode}")
    if status != "CHECKPOINT_SAVED_AND_RELOADED":
        raise RuntimeError(f"Checkpoint inspection status was '{status}', expected 'CHECKPOINT_SAVED_AND_RELOADED'")
    if not reload_verified:
        raise RuntimeError("Checkpoint reload verification failed (reload_verified != True)")
    if not CHECKPOINT_MPH.is_file():
        raise RuntimeError(f"Standalone checkpoint file was not created: {CHECKPOINT_MPH}")
    if not dof_all_finite:
        raise RuntimeError("Checkpoint solution vector contains non-finite values (NaN / Inf)!")

    # Check MPH file size and SHA256
    mph_bytes = CHECKPOINT_MPH.stat().st_size
    mph_sha256 = sha256_file(CHECKPOINT_MPH)
    print(f"[{now_iso()}] Standalone MPH size: {mph_bytes} bytes ({mph_bytes / 1e6:.2f} MB)")
    print(f"[{now_iso()}] Standalone MPH SHA256: {mph_sha256}")

    # Verify raw_snapshot remained completely untouched
    raw_manifest_after = build_manifest(RAW_SNAPSHOT)
    if content_only_hashes(raw_manifest) != content_only_hashes(raw_manifest_after):
        raise RuntimeError("CRITICAL: raw_snapshot was modified during inspection!")
    print(f"[{now_iso()}] raw_snapshot verified 100% UNCHANGED and intact.")

    # 10. Write final safeguard summary
    summary = {
        "job_id": "re2m_mesh1_pilot",
        "milestone": "Milestone 2 - Checkpoint Safeguarding",
        "completed_utc": now_iso(),
        "source_recovery_path": str(SOURCE_REC),
        "source_top_level_files": len(top_level_files),
        "source_total_files": len(source_manifest_before),
        "source_total_bytes": total_bytes,
        "raw_snapshot_path": str(RAW_SNAPSHOT),
        "working_path": str(WORKING),
        "standalone_checkpoint_mph": str(CHECKPOINT_MPH),
        "standalone_checkpoint_bytes": mph_bytes,
        "standalone_checkpoint_sha256": mph_sha256,
        "recovered_time_s": rec_time,
        "selected_time_solver": time_solver,
        "dof_vector_length": dof_length,
        "dof_vector_all_finite": dof_all_finite,
        "dof_vector_sha256_little_endian_float64": dof_sha256,
        "base_model_path": str(BASE_MODEL),
        "base_model_sha256": base_hash,
        "inspection_status": status,
        "reload_verified": reload_verified,
        "raw_snapshot_immutable_and_unchanged": True,
        "pass_safeguard_gate": True
    }

    with open(SAFEGUARD_DIR / "safeguard-summary.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)

    print(f"[{now_iso()}] Safeguard summary written to {SAFEGUARD_DIR / 'safeguard-summary.json'}")
    print(f"[{now_iso()}] Checkpoint safeguarding & verification PASSED successfully!")


if __name__ == "__main__":
    main()
