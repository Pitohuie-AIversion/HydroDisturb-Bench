# COMSOL 6.0 Production MCP Server (`comsol60_mcp`)

Standalone, production-grade Model Context Protocol (MCP) server for **COMSOL Multiphysics 6.0** (`6.0.0.318`), providing Copy-on-Write (CoW) safety, SHA-256 integrity verification, atomic staging, cross-process solver locking, detached background job control, and full 6-stage simulation lifecycle automation.

`comsol60_mcp` has **zero runtime dependency** on `hydro_disturb_bench` or `comsol55_mcp` and isolates all state (`COMSOL60_MCP_JOB_DIR` defaulting to `~/.comsol60_mcp/jobs`, `COMSOL60_MCP_LOCK_DIR`, `COMSOL60_ROOT`) so COMSOL 6.0, 5.5, and 6.4 workflows never collide.

---

## 1. Host Environment Probe Baseline

Verified empirically against the host environment (`2026-12-29`):

| Component | Probe Finding | Status / Handling |
| :--- | :--- | :--- |
| **COMSOL 6.0 Root** | `C:\Program Files\COMSOL\COMSOL60\Multiphysics` (`6.0.0.318`) | Present; auto-detected or overridden via `COMSOL60_ROOT` (Registry `HKLM\SOFTWARE\COMSOL\COMSOL60\COMSOLROOT`) |
| **Binaries** | `bin\win64\{comsolbatch.exe, comsolcompile.exe, comsolmphserver.exe, comsol.exe}` | Present (`comsolbatch.ini` enables `-Declipse.security=`) |
| **License** | `license\license.dat` (5,928 B local), `license.paid`, root `<COMSOL60_ROOT>\licenseinfo.ini` (`LicenseNumber=6464550`) | Present |
| **Bundled JDK** | `java\win64\jre\bin\java.exe` + `javac.exe` — **OpenJDK Temurin `11.0.13+8`** | Compiled via `javac.exe -encoding UTF-8 -proc:none @compile_cp.args` (or serialized `comsolcompile.exe` fallback; JDT 3.8.2 disabled) |
| **Native DLLs & JNA** | `com.sun.jna_5.8.0.v20210503-0343.jar` + `ext\{cadimport,dcm,graphicsmagick,sqlite}\win64` | JNA `AddDllDirectory` + `SetDefaultDllDirectories(0x1000)` AND `PATH` / `-Djava.library.path` + `KMP_AFFINITY=disabled` |
| **Plugins & Catalog** | `plugins/com.comsol.*.jar!/plugin.xml`: `241` physics IDs, `311` multiphysics couplings, `32` physics areas | Live runtime + offline `plugin.xml` discovery |
| **User Preferences** | `%USERPROFILE%\.comsol\v60` may lack `comsol.prefs`/`comsolserver.prefs`; `initStandalone(true)` resets `3drend` to `ogl` | Require both prefs files before seeding from `v60`, else seed from `<COMSOL60_ROOT>\comsol.prefs` + minimal `comsolserver.prefs`; enforce `sw` after `initStandalone(true)` |
| **Python Runtime** | `C:\Users\senlien\Desktop\Python312\python.exe` — Python `3.12.8` (`mcp==2.4.0`, `pydantic==2.14.4`, `numpy==2.5.5`, `pytest==9.2.0`, `ruff==0.17.8`) | Uses `runpy` bootstrap for `python312._pth` compatibility and stdlib `msvcrt`/`fcntl` locks |

---

## 2. Quick Start & MCP Client Mounting

### Run Directly (Zero-Stdout Safe `stdio` Transport)

```powershell
& "C:\Users\senlien\Desktop\Python312\python.exe" -c "import runpy, sys; sys.path.insert(0, r'c:\Users\senlien\Desktop\HydroDisturb-Bench\comsol60_mcp\src'); runpy.run_module('comsol60_mcp', run_name='__main__', alter_sys=True)" --transport stdio --log-level INFO
```

### Mount in MCP Client (`configs/mcp_config.json`)

```json
{
  "mcpServers": {
    "comsol60_mcp": {
      "command": "C:\\Users\\senlien\\Desktop\\Python312\\python.exe",
      "args": [
        "-c",
        "import runpy, sys; sys.path.insert(0, r'c:\\Users\\senlien\\Desktop\\HydroDisturb-Bench\\comsol60_mcp\\src'); runpy.run_module('comsol60_mcp', run_name='__main__', alter_sys=True)",
        "--transport",
        "stdio"
      ],
      "env": {
        "PYTHONUNBUFFERED": "1",
        "PYTHONUTF8": "1",
        "COMSOL60_ROOT": "C:\\Program Files\\COMSOL\\COMSOL60\\Multiphysics",
        "COMSOL60_MCP_LAUNCH_MODE": "auto",
        "COMSOL60_MCP_JAVA_HEAP": "2g",
        "KMP_AFFINITY": "disabled"
      }
    }
  }
}
```

---

## 3. Environment Variables

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `COMSOL60_ROOT` | Auto-detected (`C:\Program Files\COMSOL\COMSOL60\Multiphysics`) | Explicit COMSOL 6.0 root directory (never falls back to 5.5 or 6.1–6.4) |
| `COMSOL60_MCP_JOB_DIR` | `~/.comsol60_mcp/jobs` | Persistent detached solve job & checkpoint directory |
| `COMSOL60_MCP_LOCK_DIR` | `<temp>/comsol60_mcp_locks` | Cross-process solver/compiler lock directory |
| `COMSOL60_MCP_LAUNCH_MODE` | `auto` (`auto \| standalone \| native`) | JVM launch mode (`standalone` bypasses `comsolbatch.exe`) |
| `COMSOL60_MCP_COMPILER` | `auto` (`auto \| javac \| comsolcompile`) | Java 11 compiler selector (`jdt` is rejected fail-closed) |
| `COMSOL60_MCP_JAVA_HEAP` | `2g` | Standalone JVM `-Xmx` heap size |
| `COMSOL60_MCP_NP` | Unset | Forwarded as `-np <val>` to `comsolbatch` |
| `COMSOL60_MCP_NUMASETS` / `COMSOL60_MCP_NUMAFIRST` | Unset | Forwarded as `-numasets` / `-numafirst` to `comsolbatch` |
| `COMSOL60_MCP_TMPDIR` / `COMSOL60_MCP_PREFSDIR` | Unset | Forwarded as `-tmpdir` / `-prefsdir` to `comsolbatch` |
| `COMSOL60_MCP_BATCH_ARGS` | Unset | Extra shell-split flags forwarded to `comsolbatch` |

---

## 4. Tools, Resources & Prompt Reference (47 Tools, 8 Resources, 1 Prompt)

- **Discovery & Catalog (6)**: `inspect_environment`, `discover_catalog`, `search_physics`, `search_couplings`, `get_api_manifest`, `inspect_interface`
- **Read-Only Introspection (2)**: `inspect_model`, `inspect_node`
- **6-Stage Modeling & Workflow (9)**: `create_model`, `set_parameters`, `apply_geometry`, `apply_material`, `apply_physics`, `apply_mesh`, `create_and_run_study`, `run_workflow`, `evaluate_results`
- **Reverse-Engineering, Graphics & Extended Lifecycle (8)**: `export_to_java`, `export_image`, `execute_java`, `apply_definitions`, `manage_study_solver`, `apply_postprocess`, `apply_advanced_apis`, `manage_nodes`
- **Detached Job Lifecycle (6)**: `submit_solve`, `get_job_status`, `list_jobs`, `list_checkpoints`, `cancel_job`, `resume_job`
- **Checkpoint Series, Convergence, Comparison & Chunked Response (9)**: `read_checkpoint_series`, `read_restart_trial_series`, `estimate_restart_timescale`, `assess_time_step_convergence`, `assess_mesh_convergence`, `compare_solver_runs`, `assess_solver_repeatability`, `assess_restart_accuracy`, `read_response_chunk`
- **Unified Core Extensions (`comsol_mcp_core`, 7)**: `prepare_hpc_bundle`, `export_field_binary`, `audit_cfd_guardrails`, `evaluate_tier1_gate`, `detect_limit_cycle_onset`, `watch_solver_log`, `get_dashboard_snapshot`
- **Resources (8)**: `comsol://env`, `comsol://catalog`, `comsol://api-manifest`, `comsol://catalog/all`, `comsol://models/{path}`, `comsol://models/{+path}`, `comsol://interface/{interface_id}`, **`ui://comsol-mcp/dashboard`** (MIME `text/html;profile=mcp-app` — offline self-contained HTML/SVG MCP App telemetry UI panel displaying 4-slot NUMA scheduler occupancy, host RAM/disk guardrails, solver convergence curves, and contour thumbnail previews, paired with `get_dashboard_snapshot`)
- **Prompt (1)**: `multiphysics-workflow-sop`

---

## 5. COMSOL 6.0 API Compatibility Summary

Machine-readable manifest: `configs/compatibility_matrix.json`.

- **Supported in 6.0 (enabled)**: `Model.{title,description,excludeComputedDataInMph}`, `Model.getEntityFromModelPath`, `Model.thermodynamics()`, `Model.externalInterface()`, `TableFeature.addRows`, `ReportFeature.{exportTemplateFile,importTemplateFile}`, `View.clip`, `FunctionFeature.importData(String)`, `Selection.entities()`, `MaterialModel.set(...)`, `MultiphysicsCouplingID` (all 7 metadata methods), `ApplModeID.isPDE()`, `Pair.elementwise`, `Model.{reduced,massProp,extraDim,ode,common,view}`, `ModelUtil.{hasProductForFile,checkoutLicenseForFile,checkoutLicense}`.
- **Transparently adapted in 6.0**: `hasTag(list.tags(), tag)`, `ApplModeID` missing visibility flags, `GeomMeasureFinal.{getVolume,getBoundaryVolume,getBoundingBox,getNEntities}`, `PhysicsProp` property helper, 1-arg `model.ode().create(tag)`, `export_to_java` UTF-8 + default-charset decoding.
- **Guarded fail-closed (`API_UNSUPPORTED`)**: `Ode.field`, `Model.envmap()`, `Results.colorTable()`, `Results.configuration()`, `MeshSequence.{lockMesh,isLocked}`, `MultiphysicsCoupling.{feature,create}`, 8 absent `Pair` contact properties (`extTol`, `compatibleMeshesTol`, `contactSearchDist`, `contactSearchTol`, `contactSelectionType`, `manualFrame`, `excludeSource`, `excludeDestination`), and `GeomExport.setType(String)`.
