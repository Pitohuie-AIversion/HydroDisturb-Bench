# COMSOL 5.5 Production MCP Server (`comsol55_mcp`)

Standalone, production-grade Model Context Protocol (MCP) server for **COMSOL Multiphysics 5.5** (`5.5.0.359`), providing Copy-on-Write (CoW) safety, SHA-256 integrity verification, atomic staging, cross-process solver locking, detached background job control, and full 6-stage simulation lifecycle automation.

`comsol55_mcp` has **zero runtime dependency** on `hydro_disturb_bench` and isolates all state (`COMSOL55_MCP_JOB_DIR` defaulting to `~/.comsol55_mcp/jobs`, `COMSOL55_MCP_LOCK_DIR`, `COMSOL55_ROOT`) so COMSOL 5.5 and COMSOL 6.4 workflows never collide.

---

## 1. Host Environment Probe Baseline

Verified empirically against the host environment (`2026-12-29`):

| Component | Probe Finding | Status / Handling |
| :--- | :--- | :--- |
| **COMSOL 5.5 Root** | `C:\Program Files\COMSOL\COMSOL55\Multiphysics` (`5.5.0.359`) | Present; auto-detected or overridden via `COMSOL55_ROOT` |
| **Binaries** | `bin\win64\{comsolbatch.exe, comsolcompile.exe, comsolmphserver.exe, comsol.exe}` | Present (`comsolbatch.ini` enables `-Declipse.security`) |
| **License** | `license\license.dat` (5,521 B local, no license server required), `license.paid`, `LicenseNumber=6464555` | Present |
| **Bundled JVM** | `java\win64\jre\bin\java.exe` — **OpenJDK 1.8.0_222-b10** (**no `javac.exe`**) | Compiled via Eclipse JDT `3.8.2` (`-1.7 -proc:none`) or locked `comsolcompile.exe` |
| **Plugins & Catalog** | 241 plugin JARs; 21 physics JARs (`200 <physicsid>`, `218 <multiphysics>`, `31 <physicsarea>`) | Live runtime + offline `plugin.xml` discovery |
| **Missing 6.4 Libs** | No `com.sun.jna_*.jar`, no `org.osgi.slf4j.osgi*.jar` | Native DLL dirs injected into `PATH` and `-Djava.library.path` |
| **User Preferences** | `%USERPROFILE%\.comsol\v55` absent on fresh hosts | Fallback seeding from `<COMSOL55_ROOT>\comsol.prefs` + minimal `comsolserver.prefs` |
| **Python Runtime** | `C:\Users\senlien\Desktop\Python312\python.exe` — Python `3.12.8` (`mcp==2.4.0`, `pydantic==2.14.4`, `numpy==2.5.5`, `pytest==9.2.0`, `ruff==0.17.8`; `python312._pth` ignores `PYTHONPATH`) | Ready (uses stdlib `msvcrt`/`fcntl` locks and `runpy` worker bootstrap) |

---

## 2. Quick Start & MCP Client Mounting

### Install (Editable or Standalone)

```powershell
& "C:\Users\senlien\Desktop\Python312\python.exe" -m pip install --no-build-isolation -e c:\Users\senlien\Desktop\HydroDisturb-Bench\comsol55_mcp
```

### Run Directly (Zero-Stdout Safe `stdio` Transport)

```powershell
& "C:\Users\senlien\Desktop\Python312\python.exe" -c "import runpy, sys; sys.path.insert(0, r'c:\Users\senlien\Desktop\HydroDisturb-Bench\comsol55_mcp\src'); runpy.run_module('comsol55_mcp', run_name='__main__', alter_sys=True)" --transport stdio --log-level INFO
```

Or via the installed console script / `-m comsol55_mcp` once editable-installed:

```powershell
comsol55-mcp --transport stdio
```

Supported transports: `stdio` (default), `sse`, `streamable-http`.

### Mount in MCP Client (`configs/mcp_config.json`)

Standard configuration (`configs/mcp_config.json`, when `comsol55_mcp` is editable-installed or on `sys.path`):

```json
{
  "mcpServers": {
    "comsol55_mcp": {
      "command": "C:\\Users\\senlien\\Desktop\\Python312\\python.exe",
      "args": [
        "-m",
        "comsol55_mcp",
        "--transport",
        "stdio"
      ],
      "env": {
        "PYTHONPATH": "c:\\Users\\senlien\\Desktop\\HydroDisturb-Bench\\comsol55_mcp\\src",
        "COMSOL55_ROOT": "C:\\Program Files\\COMSOL\\COMSOL55\\Multiphysics",
        "COMSOL55_MCP_LAUNCH_MODE": "auto",
        "COMSOL55_MCP_JAVA_HEAP": "2g",
        "KMP_AFFINITY": "disabled"
      }
    }
  }
}
```

If running **without** `pip install -e ./comsol55_mcp` on a Windows Python distribution whose `python312._pth` ignores `PYTHONPATH`, use the `runpy` bootstrap in `args`:

```json
{
  "mcpServers": {
    "comsol55_mcp": {
      "command": "C:\\Users\\senlien\\Desktop\\Python312\\python.exe",
      "args": [
        "-c",
        "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module('comsol55_mcp', run_name='__main__', alter_sys=True)",
        "c:\\Users\\senlien\\Desktop\\HydroDisturb-Bench\\comsol55_mcp\\src",
        "--transport",
        "stdio"
      ],
      "env": {
        "COMSOL55_ROOT": "C:\\Program Files\\COMSOL\\COMSOL55\\Multiphysics",
        "COMSOL55_MCP_LAUNCH_MODE": "auto",
        "COMSOL55_MCP_JAVA_HEAP": "2g",
        "KMP_AFFINITY": "disabled"
      }
    }
  }
}
```

> **Windows `python312._pth` / `PYTHONPATH` Note**: Detached `submit_solve` / `resume_job` background workers (`jobs.launch()`) automatically inject the package source directory via `sys.path` + `runpy.run_module('comsol55_mcp.job_worker', ...)`, so background jobs work reliably both when pip-installed and directly from the workspace source tree.

### Windows 5.5 Launch Modes (`standalone` vs `comsolbatch`) & `KMP_AFFINITY`

- **`standalone` vs `comsolbatch` (`COMSOL55_MCP_LAUNCH_MODE`)**:
  - `auto` (default): Uses `standalone_java_api` (JRE `1.8.0_222` with native DLL `PATH` and `-Djava.library.path`) for offscreen graphics (`export_image`), catalog/interface discovery, `export_to_java`, `execute_java(..., standalone=True)`, detached `job_worker` solves, when `comsolbatch.ini` enables `-Declipse.security`, or as an automatic fallback if `comsolbatch.exe` raises `AccessControlException`, `OMP: Error #114`, or `FlNativeException`/`UnsatisfiedLinkError`.
  - `standalone`: Forces `standalone_java_api` for all bridge commands (incompatible with `COMSOL55_MCP_BATCH_ARGS` / `-np` CLI batch flags).
  - `native`: Requires `comsolbatch.exe` without standalone fallback (except graphics/catalog/export-to-java commands).
- **Intel OpenMP (`KMP_AFFINITY=disabled`)**: Handled automatically in the COMSOL 5.5 Java subprocess environment (`java_bridge` helpers) so multi-socket Windows hosts do not abort inside Intel MKL/OpenMP affinity initialization (`OMP: Error #114`).

---

## 3. Environment Variables

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `COMSOL55_ROOT` | Auto-detected (`C:\Program Files\COMSOL\COMSOL55\Multiphysics`) | Explicit COMSOL 5.5 root directory (never falls back to 6.4) |
| `COMSOL55_MCP_JOB_DIR` | `~/.comsol55_mcp/jobs` | Persistent detached solve job & checkpoint directory |
| `COMSOL55_MCP_LOCK_DIR` | `<temp>/comsol55_mcp_locks` | Cross-process solver/compiler lock directory |
| `COMSOL55_MCP_LAUNCH_MODE` | `auto` (`auto \| standalone \| native`) | JVM launch mode (`standalone` bypasses `comsolbatch.exe`) |
| `COMSOL55_MCP_COMPILER` | `auto` (`auto \| jdt \| comsolcompile`) | Java 7 compiler selector (Eclipse JDT `3.8.2` `-1.7 -proc:none` preferred) |
| `COMSOL55_MCP_JAVA_HEAP` | `2g` | Standalone JVM `-Xmx` heap size |
| `COMSOL55_MCP_NP` | Unset | Forwarded as `-np <val>` to `comsolbatch` |
| `COMSOL55_MCP_NUMASETS` / `COMSOL55_MCP_NUMAFIRST` | Unset | Forwarded as `-numasets` / `-numafirst` to `comsolbatch` |
| `COMSOL55_MCP_TMPDIR` / `COMSOL55_MCP_PREFSDIR` | Unset | Forwarded as `-tmpdir` / `-prefsdir` to `comsolbatch` |
| `COMSOL55_MCP_BATCH_ARGS` | Unset | Extra shell-split flags forwarded to `comsolbatch` |

---

## 4. Tools, Resources & Prompt Reference (47 Tools, 8 Resources, 1 Prompt)

### 4.1 Environment & Catalog Discovery (6 Tools)
- `inspect_environment(use_runtime=True, include_hidden=False, include_deprecated=False)` — Returns COMSOL 5.5 root/toolchain (`jre 1.8.0_222`, `javac_exists=False`, JDT jar), licensed products, catalog counts, safety contracts, and `unsupported_64_apis`.
- `discover_catalog(include_hidden=False, include_deprecated=False, check_licenses=True, use_runtime=True, module="", sdim=None, licensed_only=True, limit=80, offset=0, kind="all", fields="compact")` — Context-bounded paginated catalog (`minimal | compact | full`).
- `search_physics(query="", module="", sdim=None, licensed_only=True, use_runtime=True, include_hidden=False, include_deprecated=False, limit=40, offset=0, fields="compact")`
- `search_couplings(query="", module="", sdim=None, required_physics="", licensed_only=True, use_runtime=True, include_hidden=False, include_deprecated=False, limit=40, offset=0, fields="compact")`
- `get_api_manifest(subsystem="", include_catalog_ids=False, use_runtime=True, offset=0, limit=200)` — Returns the 26 COMSOL 5.5-supported lifecycle subsystems plus `unsupported_in_55` metadata.
- `inspect_interface(interface_id, kind="auto", sdim=None, axisymmetric=False, active_physics=None, check_licenses=True, use_runtime=True)` — Evaluates license, spatial dimension, axisymmetric, and required host-physics preconditions.

### 4.2 Read-Only Introspection (2 Tools)
- `inspect_model(model_path)` — Read-only model hierarchy, parameters, components, geometries, meshes, physics, studies, solvers, and datasets (SHA-256 verified).
- `inspect_node(model_path, target, timeout_sec=120.0)` — Read-only property, allowed-values, and selection inspection for any supported COMSOL 5.5 node path or `{category, tag, feature_tag, feature_path, ...}`.

### 4.3 Modeling, Definitions, Geometry & Materials (5 Tools)
- `create_model(output_path, dim=3, name="Model", comp_tag="comp1", geom_tag="geom1", mesh_tag="mesh1", length_unit="m", allow_overwrite=False, timeout_sec=120.0, axisymmetric=False)`
- `set_parameters(source_model, output_model, parameters, allow_overwrite=False, timeout_sec=300.0)`
- `apply_definitions(source_model, output_model, model=None, param_groups=None, functions=None, variables=None, couplings=None, coord_systems=None, selections=None, pairs=None, common=None, probes=None, views=None, comp_tag="comp1", geom_tag="geom1", allow_overwrite=False, timeout_sec=300.0, extra_dims=None, mass_properties=None, thermodynamics=None)`
- `apply_geometry(source_model, output_model, operations, comp_tag="comp1", geom_tag="geom1", allow_overwrite=False, timeout_sec=300.0)`
- `apply_material(source_model, output_model, material, comp_tag="comp1", allow_overwrite=False, timeout_sec=300.0)`

### 4.4 Physics & Meshing (2 Tools)
- `apply_physics(source_model, output_model, physics_list, multiphysics_list=None, comp_tag="comp1", geom_tag="geom1", allow_overwrite=False, timeout_sec=300.0)`
- `apply_mesh(source_model, output_model, mesh_spec, allow_overwrite=False, timeout_sec=600.0)`

### 4.5 Solving & Detached Job Management (9 Tools)
- `create_and_run_study(source_model, output_model, study_spec, allow_overwrite=False, timeout_sec=1800.0, lock_dir=None, min_free_disk_bytes=None, min_available_memory_bytes=None, memory_profile=None, license_check="off", license_products=None)`
- `manage_study_solver(source_model, output_model, study=None, solver_sequences=None, batch=None, solver_events=None, allow_overwrite=False, timeout_sec=1800.0, lock_dir=None, min_free_disk_bytes=None, min_available_memory_bytes=None, memory_profile=None, license_check="off", license_products=None)`
- `run_workflow(plan, source_model=None, output_model=None, allow_overwrite=False, timeout_sec=1800.0, lock_dir=None, min_free_disk_bytes=None, min_available_memory_bytes=None, memory_profile=None, license_check="off", license_products=None)`
- `submit_solve(source_model, output_model, study_tags=None, solver_tag=None, time_points_s=None, checkpoint_every=20, stationary_batches=None, timeout_sec=None, skip_repeated_bdf_init=True, transient_mode="restart", bdf_steps_per_interval=None, expected_source_sha256=None, min_free_disk_bytes=None, min_available_memory_bytes=None, preflight_only=False, memory_profile=None, license_check="off", license_products=None, bdf_restart_refinement=None, bdf_restart_window_s=None, model_check="off", quality_checks=None, reference_job_id=None, bdf_restart_candidates=None)` — Detached background solve with preflight, segmented BDF restart/replay, scalar quality checks, and continuous reference gating.
- `get_job_status(job_id)`
- `list_jobs(limit=20, offset=0, state=None)`
- `list_checkpoints(job_id, offset=0, limit=20)`
- `cancel_job(job_id)`
- `resume_job(job_id, timeout_sec=None, bdf_steps_per_interval=None, preflight_only=False, bdf_restart_refinement=None, bdf_restart_window_s=None, bdf_restart_candidates=None)`

### 4.6 Checkpoint Series, Convergence, Comparison & Chunked Response (9 Tools)
- `read_checkpoint_series(job_id, checkpoint_index, metric_name, offset=0, limit=100)` — Page accepted transient quality metric rows (`local frame`, `global_frame`, `time_s`, `value`, plus `reference_value` and `signed_error` when reference-checked) with full-series SHA-256 verification without loading an MPH.
- `read_restart_trial_series(job_id, stage_index, trial_index, metric_name, offset=0, limit=100)` — Inspect rejected restart trial error series from the stopped attempt (`failed_restart_trials`) against the pinned continuous reference.
- `estimate_restart_timescale(job_id, checkpoint_index, field_names, timeout_sec=120)` — Read-only COMSOL 5.5 Java 7 inspection of 1–3 qualified DOFs on a committed transient checkpoint to compute `||U||/||UDot||` timescale and directional cosine.
- `assess_time_step_convergence(job_ids, metric_name, max_abs_change, max_first_new_change=None)` — Compare 3–8 completed transient jobs from coarse to fine step settings without starting COMSOL.
- `assess_mesh_convergence(job_ids, metric_name, component_tag, mesh_tag, max_abs_change, max_first_new_change=None, max_change_fraction_of_peak=None)` — Verify mesh refinement sensitivity across 3–8 jobs sharing solver/BDF settings using source-model inspections (`inspect_model` cache or read-only COMSOL).
- `compare_solver_runs(left_job_id, right_job_id, metric_name, max_abs_error, max_first_new_error=None)` — Compare two completed transient jobs at identical BDF settings across all saved frames without starting COMSOL.
- `assess_solver_repeatability(job_ids, metric_name, max_abs_error, max_first_new_error=None)` — Measure within-backend and cross-backend repeatability across 2–8 completed transient jobs without solving.
- `assess_restart_accuracy(job_ids, metric_name, max_abs_error, max_first_new_error, max_seam_gap=None)` — Verify 1–8 completed restart jobs against their pinned continuous references across all frames, first new frames, and seam gaps without starting COMSOL.
- `read_response_chunk(response_id, offset=0)` — Stream base64-encoded 32 KB chunks of `_full_response` payloads cached in the shared process-local `comsol_mcp_core.response_chunks` store.

### 4.7 Postprocessing, Export & Meta-Tools (7 Tools)
- `evaluate_results(model_path, evaluations, timeout_sec=300.0)`
- `apply_postprocess(source_model, output_model, postprocess, allow_overwrite=False, timeout_sec=300.0)`
- `export_image(model_path, output_image_path, plot_tag, width=1200, height=800, solnum=None, allow_overwrite=False, timeout_sec=180.0)` — Offscreen `-Dcs.3drend=sw` PNG export with isolated preferences and readback verification.
- `apply_advanced_apis(source_model, output_model, extra_dims=None, mass_properties=None, thermodynamics=None, reduced_models=None, external_interfaces=None, low_level_fem=None, comp_tag="comp1", geom_tag="geom1", allow_overwrite=False, timeout_sec=300.0)`
- `manage_nodes(source_model, output_model, node_ops, allow_overwrite=False, timeout_sec=300.0, comp_tag="comp1")`
- `export_to_java(model_path, output_java_path, allow_overwrite=False, timeout_sec=120.0)`
- `execute_java(java_snippet, source_model=None, output_model=None, is_graphics=False, allow_overwrite=False, timeout_sec=300.0, lock_dir=None, standalone=False)` — Compiles strict Java 7 (`-1.7`) snippets via Eclipse JDT.

### 4.8 Unified Core Extensions: HPC, CFD Guardrails, Watchdog & UI Panel (7 Tools)
- `prepare_hpc_bundle(model_path, output_dir, *, target_cluster="bscc-a8", target_comsol_version="6.4.0.293", ...)` — Stage cross-platform POSIX/Slurm HPC bundles with portability scanning, pure-LF shell scripts, and optional slim seed generation.
- `export_field_binary(model_path, output_npy_path, dataset_tag="auto", expressions=None, solnums="auto", grid=None, axis_order="C_Z_Y_X", ...)` — Export 3D/2D transient flow-field tensors to `.npy`, HDF5 v2.0, or BFloat16 memmap caches with optional nondimensionalization.
- `audit_cfd_guardrails(reynolds_number=None, diameter_m=0.3, u0_m_s=None, ..., rtol=None, dt_max=None, ntolfact=None, ...)` — Enforce $y^+ \le 1.0$ prism boundary-layer scaling, `rtol`/`dt_max`/`ntolfact` numerical precision gates, and host RAM/disk guardrails.
- `evaluate_tier1_gate(t_s, cl, cd, u0_m_s, diameter_m=0.3, ref_st=None, ref_cd_mean=None, ref_cl_rms=None, ref_cl_amp=None, yplus_max=None, min_cycles=5)` — Evaluate Tier 1 vortex-shedding KPIs ($St$, $\bar{C}_D$, $C_{L,\mathrm{rms}}$, $C_{L,\mathrm{amp}}$) and drift thresholds.
- `detect_limit_cycle_onset(t_s, cl, u0_m_s, diameter_m=0.3, cd=None, window_cycles=5, tol_pct=1.0)` — Identify stationary limit-cycle onset across sliding vortex-shedding cycles.
- `watch_solver_log(job_id=None, log_path=None, auto_stop=False, stall_timeout_sec=1800.0, divergence_patience=5)` — Parse live COMSOL solver logs for stall, non-finite residuals, or fatal divergence patterns with optional auto-stop.
- `get_dashboard_snapshot(include_html=False, max_points=200)` — Return structured JSON telemetry (4-slot NUMA scheduler occupancy, RAM/disk guardrails, solver convergence curves, and contour thumbnail previews) paired with the `ui://comsol-mcp/dashboard` MCP App UI panel.

### 4.9 Resources (8) & Prompt (1)
- Static Resources (5):
  - `comsol://env` — Local COMSOL 5.5 installation, toolchain, plugin JARs, and safety contract summary (`application/json`).
  - `comsol://catalog` — Offline `plugin.xml` summary of installed COMSOL 5.5 physics and coupling IDs (`application/json`).
  - `comsol://api-manifest` — Canonical COMSOL 5.5 Model API lifecycle subsystem manifest (`application/json`).
  - `comsol://catalog/all` — Ultra-compact tuple roster for all physics and multiphysics coupling IDs (`application/json`).
  - `ui://comsol-mcp/dashboard` — Offline self-contained HTML/SVG MCP App UI panel (`text/html;profile=mcp-app`) displaying 4-slot NUMA scheduler occupancy, RAM/disk guardrails, solver convergence curves, and contour thumbnail previews, paired with `get_dashboard_snapshot`.
- Resource URI Templates (3): `comsol://models/{path}`, `comsol://models/{+path}`, `comsol://interface/{interface_id}`
- Prompt (1): `multiphysics-workflow-sop(physics_domain="general", objective="")`

---

## 5. COMSOL 5.5 vs 6.4 Interface Difference & Adaptation Matrix

Machine-readable manifest: `configs/compatibility_matrix.json`.

| Area / API | COMSOL 6.4 (`hydro_comsol`) | COMSOL 5.5 Status | Adaptation / Guard in `comsol55_mcp` |
| :--- | :--- | :--- | :--- |
| **JDK & Compiler** | OpenJDK 21 (`javac.exe`, `-proc:none`) | OpenJDK `1.8.0_222`, **no `javac.exe`**; Eclipse JDT `3.8.2` max `-1.7` | Compile with JDT `-1.7 -proc:none` + explicit JAR list (`@compile_cp.args` / manifest JAR, never `plugins/*`), serialized `comsolcompile.exe` fallback; omit `-XX:+UseAllWindowsProcessorGroups`; enforce Java 7 syntax (no `var`, lambdas, `List.of`, `ProcessHandle`). |
| **Native DLLs & OpenMP** | `com.sun.jna` (`AddDllDirectory`) | **`com.sun.jna` absent** | Prepend `bin/win64`, `lib/win64`, `java/win64/jre/bin`, `ext/*/win64` to `PATH` & `-Djava.library.path`; inject `KMP_AFFINITY=disabled` automatically. |
| **`comsolbatch` Security** | Unrestricted batch execution | `comsolbatch.ini` enables `-Declipse.security` | Auto-prefer `standalone_java_api` on Windows when `-Declipse.security` is active; detect `AccessControlException` / `OMP: Error #114` in `_batch_startup_failure` and fall back unless `native` mode is forced. |
| **`export_image` `sw` Prefs** | Seeds `%USERPROFILE%\.comsol\v64`; `-Dcs.3drend=sw` | `v55` profile may be absent; `initStandalone(true)` resets `3drend` to `ogl` | Seed from `v55` if present else `<COMSOL55_ROOT>\comsol.prefs` + minimal `comsolserver.prefs`; call `ModelUtil.setPreference("graphics.rendering.3drend", "sw")` and `ModelUtil.setPreference("graphics.image.softwareimageexport", "on")` after `initStandalone(true)` and verify readback. |
| **`ModelEntityList.hasTag`** | `.hasTag(tag)` on `*List` / `Results` | **Absent in 5.5** | Helper `hasTag(list.tags(), tag)` across all Java bridge and generated snippets. |
| **`ApplModeID` & `MultiphysicsCouplingID`** | 7 wizard/visibility methods + `optionalCouplingTypes()` | **All 7 `ApplModeID` visibility methods absent** (`getReference()` returns `.mphphb`/class metadata); `CouplingID.{isHiddenInModelWizard,optionalCouplingTypes}` absent | Derive `is_deprecated` from description/`plugin.xml` metadata; default missing flags cleanly and merge `plugin.xml` areas/templates. |
| **`Model.getEntityFromModelPath`** | Path lookup fallback | **Absent in 5.5** | Traverse via `resolveByCategory` / `resolveNodeTarget`. |
| **`TableFeature.addRows`** | `tf.addRows(double[][])` | **Absent in 5.5** (has `addRow(double[])`) | Loop rows and call `tf.addRow(row)` transparently. |
| **`GeomMeasureFinal`** | `getArea()`, `getLength()`, `getPerimeter()` | **Absent in 5.5** | Expose `getVolume()`, `getBoundaryVolume()`, `getBoundingBox()`, `getNEntities()`. |
| **`FunctionFeature.importData`** | `importData(String path)` | **Absent in 5.5** (no-arg `importData()`) | Set `filename` property first, then call `fn.importData()`. |
| **`Selection.entities()`** | No-arg `Selection.entities()` | **Absent in 5.5** (`inputEntities()`, `entities(int)`) | `readSelectionEntities()` helper trying `inputEntities()` then `entities(inputDimension())`. |
| **`MaterialModel` / `PhysicsProp`** | Extend `ParameterEntity` | Implement `ParameterContainer` | Dedicated `applyMaterialModelProperties()` / `applyPhysicsPropProperties()` helpers. |
| **`OdeList` / `Ode.field()`** | 2-arg `create(tag, refTag)` & `Ode.field()` | **1-arg `create(tag)` only; `field()` absent** | Use `model.ode().create(tag)`; guard `Ode.field()` with `API_UNSUPPORTED`. |
| **`export_to_java` Encoding** | `Files.readAllLines(..., UTF_8)` | May emit locale charset (`zh_CN`) | Try UTF-8 decode, fall back cleanly to `Charset.defaultCharset()` / replacement decoding. |
| **6.4-Only Subsystems & APIs** | `thermodynamics`, `externalInterface`, `envmap`, `colorTable`, `configuration`, `Model.{title,description,excludeComputedDataInMph}`, `MeshSequence.lockMesh`, `ReportFeature.{exportTemplateFile,importTemplateFile}`, nested `MultiphysicsCoupling.feature`, 9 `Pair` contact props, `GeomExport.setType`, `View.clip` | **Absent in 5.5** | Guarded deterministically at both Python (`toolbox.py`) and Java (`UniversalWorkflowBridge55.java`) layers with **`API_UNSUPPORTED`** (`ApiUnsupportedError`). |

---

## 6. Environment Probe & Verification Report

### 6.1 Environment Probe Summary
- **COMSOL 5.5 installation**: `C:\Program Files\COMSOL\COMSOL55\Multiphysics` (`COMSOL 5.5.0.359 README`), local license (`license\license.dat`, `LicenseNumber=6464555`), 200 physics interfaces and 218 multiphysics declarations scanned across `plugins\com.comsol.*.jar!/plugin.xml`.
- **Java toolchain**: `java\win64\jre\bin\java.exe` (`OpenJDK 1.8.0_222-b10`), `javac.exe` absent, Eclipse JDT `org.eclipse.jdt.core_3.8.2.v20120814-155456.jar` (`-1.7 -proc:none`) verified operational, `com.sun.jna` absent.
- **Python & MCP runtime**: `C:\Users\senlien\Desktop\Python312\python.exe` (`3.12.8`, `mcp==2.4.0`, `pydantic==2.14.4`, `pytest==9.2.0`, `ruff==0.17.8`; `python312._pth` ignores `PYTHONPATH`).

### 6.2 Automated Verification Evidence

| Check | Command | Observed Result |
| :--- | :--- | :--- |
| **Lint (`ruff`)** | `C:\Users\senlien\Desktop\Python312\python.exe -m ruff check --no-cache --config comsol55_mcp/pyproject.toml comsol55_mcp/src` | **0 errors** (`All checks passed!`) |
| **Offline Non-Protocol Suite** | `pytest comsol55_mcp/tests --ignore=comsol55_mcp/tests/test_mcp_protocol_server.py -p no:cacheprovider -q -m "not integration"` | **104 passed**, 3 deselected (`12.20s`) — covers safety/CoW/hardlinks/staging/50KB clamping, Java 7 & 6.4-diff audits, namespace isolation, `plugin.xml` catalog & manifest parity, schemas/toolbox/mocked workflows, and jobs/preflight/quality. |
| **47-Tool Registry & Contract Check** | `create_server()` introspection & signature/docstring parity vs `hydro_disturb_bench.mcp.server` | **47 tools**, **8 resources** (5 static incl. `ui://comsol-mcp/dashboard` + 3 URI templates), **1 prompt** (`multiphysics-workflow-sop`); exact signature/docstring parity on all 9 sunk tools, shared `comsol_mcp_core.response_chunks._cache`, and Java 7 `restart_timescale` snippet compliance. |
| **Live COMSOL 5.5 E2E** | `pytest comsol55_mcp/tests -p no:cacheprovider -q -m integration` | **3 passed**, 109 deselected (`528.71s`, baseline live COMSOL 5.5 run) — live runtime `inspect_environment` / `discover_catalog` / `HeatTransfer` inspection; read-only SHA-256 inspection of `capacitor_fringing_fields.mph`; full 6-stage `HeatTransfer` build + solve + `evaluate_results` + `export_image` (`sw`) + `export_to_java` + `execute_java` + detached `submit_solve` / `get_job_status` / `list_jobs` / `list_checkpoints`. |
| **Root `hydro_comsol` Regression** | `pytest tests/test_comsol_mcp_toolbox.py tests/test_mcp_*.py tests/test_comsol_jobs.py tests/test_comsol_toolbox_unit.py -p no:cacheprovider -q --strict-markers -m "not integration and not artifact"` | **347 passed** (`65.75s`) — zero regressions in existing 6.4 `hydro_comsol` MCP modules. |
