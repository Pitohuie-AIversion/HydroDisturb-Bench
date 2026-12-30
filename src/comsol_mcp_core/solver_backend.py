"""COMSOL Direct solver selection shared by read-only preflight and the worker."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from . import (
    bdf_tolerance,
    cudss_options,
    fixed_bdf,
    restart_fields,
    restart_history,
    restart_variables,
    solver_cores,
)
from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import ApiUnsupportedError, ModelValidationError


def _require_64(profile: ComsolVersionProfile) -> None:
    if profile.version != "6.4":
        raise ApiUnsupportedError(
            f"solver_backend Java codegen requires COMSOL 6.4 (got {profile.version})"
        )


def route_marker(profile: ComsolVersionProfile = PROFILE_64) -> str:
    return f"{profile.log_prefix}_SOLVER_ROUTES="


def backend_marker(profile: ComsolVersionProfile = PROFILE_64) -> str:
    return f"{profile.log_prefix}_SOLVER_BACKEND="


def direct_marker(profile: ComsolVersionProfile = PROFILE_64) -> str:
    return f"{profile.log_prefix}_DIRECT="


DIRECT_LOOKUP = r"""
    var hdRoutes=new java.util.LinkedHashMap<String,String>();
    var hdKinds=new java.util.LinkedHashMap<String,String>();
    java.util.function.Function<com.comsol.model.SolverSequence,
        java.util.Map<String,com.comsol.model.SolverFeature>> hdDirect = hdSeq -> {
        var hdFound = new java.util.LinkedHashMap<String,com.comsol.model.SolverFeature>();
        for (String hdStepTag:hdSeq.feature().tags()) {
            var hdStep=hdSeq.feature(hdStepTag);
            if (!hdStep.isActive()) continue;
            var hdRefs=new java.util.LinkedHashMap<String,com.comsol.model.SolverFeature>();
            String hdPrefix=hdSeq.tag()+"/"+hdStepTag+"/";
            for (String hdKey:hdStep.feature().tags()) {
                var hdCoupling=hdStep.feature(hdKey);
                if (!hdCoupling.isActive()) continue;
                if ("FullyCoupled".equals(hdCoupling.getType()))
                    hdRefs.put(hdKey,hdCoupling);
                if ("Segregated".equals(hdCoupling.getType())) {
                    for (String hdGroup:hdCoupling.feature().tags()) {
                        var hdSub=hdCoupling.feature(hdGroup);
                        if (hdSub.isActive() && "SegregatedStep".equals(hdSub.getType()))
                            hdRefs.put(hdKey+"/"+hdGroup,hdSub);
                    }
                }
            }
            var hdTags=Arrays.asList(hdStep.feature().tags());
            for (var hdEntry:hdRefs.entrySet()) {
                var hdSource=hdEntry.getValue();
                String hdRef=hdSource.hasProperty("linsolver") ? hdSource.getString("linsolver") : "";
                String hdKind="unresolved";
                if (hdRef!=null && hdTags.contains(hdRef)) {
                    var hdLin=hdStep.feature(hdRef);
                    if (hdLin.isActive() && "Direct".equals(hdLin.getType())) {
                        hdKind="direct";
                        hdFound.put(hdPrefix+hdRef,hdLin);
                    } else if (hdLin.isActive() && "Iterative".equals(hdLin.getType())) {
                        hdKind="iterative";
                    }
                }
                String hdCaller=hdPrefix+hdEntry.getKey();
                hdRoutes.put(hdCaller,hdPrefix+(hdRef==null?"":hdRef));
                hdKinds.put(hdCaller,hdKind);
            }
        }
        return hdFound;
    };
    java.util.function.Supplier<String> hdRouteReport=()->{
        var hdText=new StringBuilder();
        var hdUnique=new java.util.HashSet<String>();
        int hdD=0,hdI=0,hdS=0;
        for(var hdEntry:hdRoutes.entrySet()){
            String hdCaller=hdEntry.getKey(), hdKind=hdKinds.get(hdCaller);
            if(hdCaller.split("/").length==4) hdS++;
            if("direct".equals(hdKind)){
                hdD++;
                hdUnique.add(hdEntry.getValue());
            } else if("iterative".equals(hdKind)) hdI++;
            hdText.append(hdCaller).append("\t").append(hdEntry.getValue()).append("\t")
                .append(hdKind).append("\n");
        }
        byte[] hdBytes=hdText.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8);
        String hdHash;
        try{
            var hdDigest=java.security.MessageDigest.getInstance("SHA-256");
            hdHash=java.util.HexFormat.of().formatHex(hdDigest.digest(hdBytes));
        } catch(java.security.NoSuchAlgorithmException ex){throw new IllegalStateException(ex);}
        String hdDetail=hdBytes.length==0 || hdBytes.length>1536 ? "-" :
            java.util.Base64.getEncoder().encodeToString(hdBytes);
        int hdN=hdRoutes.size();
        return hdN+" "+hdD+" "+hdI+" "+(hdN-hdD-hdI)+" "+hdS+" "+hdUnique.size()+" "+hdHash+" "+hdDetail;
    };
"""

MODEL_CHECK = DIRECT_LOOKUP + """
    boolean hdSuitable=true;
    for (String hdStudy:requestedStudies) {
        if (!Arrays.asList(model.study().tags()).contains(hdStudy)) continue;
        int hdAttached=0;
        for (String hdId:model.study(hdStudy).getSolverSequences("All")) {
            var hdTarget=model.sol(hdId);
            if (!hdTarget.isAttached()) continue;
            hdAttached++;
            if (hdDirect.apply(hdTarget).isEmpty()) hdSuitable=false;
        }
        if (hdAttached==0) hdSuitable=false;
    }
    if (Arrays.asList(model.sol().tags()).contains(targetSolver)
            && hdDirect.apply(model.sol(targetSolver)).isEmpty()) hdSuitable=false;
    System.out.println("HYDRO_SOLVER_ROUTES="+hdRouteReport.get());
    System.out.println("HYDRO_DIRECT="+(hdSuitable && !hdKinds.containsValue("unresolved")));
"""


def model_check_code(*, profile: ComsolVersionProfile = PROFILE_64) -> str:
    _require_64(profile)
    return MODEL_CHECK


def _targets(study: bool) -> str:
    if not study:
        return "hdNodes.putAll(hdDirect.apply(sol));\n"
    return """
    for (String hdId:study.getSolverSequences("All")) {
        var hdTarget=model.sol(hdId);
        if (!hdTarget.isAttached()) continue;
        var hdChosen=hdDirect.apply(hdTarget);
        if (hdGpu && hdChosen.isEmpty())
            throw new IllegalStateException("No selected Direct solver for cuDSS in "+hdId);
        hdNodes.putAll(hdChosen);
    }
    """


def configure(
    backend: str,
    *,
    study: bool,
    options: dict | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> str:
    _require_64(profile)
    if backend not in ("cpu", "cudss"):
        raise ModelValidationError(f"Unsupported resolved solver backend {backend!r}")
    return (
        DIRECT_LOOKUP
        + f"""
    boolean hdGpu={str(backend == "cudss").lower()};
    var hdNodes=new java.util.LinkedHashMap<String,com.comsol.model.SolverFeature>();
    """
        + _targets(study)
        + """
    var hdConfigured=new java.util.HashSet<>(hdNodes.keySet());
    String hdBefore=hdRouteReport.get();
    if (hdGpu && hdKinds.containsValue("unresolved"))
        throw new IllegalStateException("Unresolved active linear solver for cuDSS");
    if (hdGpu && hdConfigured.isEmpty())
        throw new IllegalStateException("No selected Direct solver for cuDSS");
    for (var hdNode:hdNodes.values()) {
        if (hdGpu) {
            hdNode.set("linsolver", "cudss");
            """
        + cudss_options.java(options, verify=False)
        + """
        } else if ("cudss".equals(hdNode.getString("linsolver"))) {
            hdNode.set("linsolver", "pardiso");
        }
    }
    """
        + _verify(options)
    )


def _verify(options: dict | None) -> str:
    return (
        """
    for (var hdNode:hdNodes.values()) {
        if (hdGpu) {
            if (!"cudss".equals(hdNode.getString("linsolver")))
                throw new IllegalStateException("cuDSS linsolver readback mismatch");
            """
        + cudss_options.java(options, verify=True)
        + """
        } else if ("cudss".equals(hdNode.getString("linsolver"))) {
            throw new IllegalStateException("CPU linsolver readback mismatch");
        }
    }
"""
    )


def readback(
    *,
    study: bool,
    options: dict | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> str:
    _require_64(profile)
    r_marker = route_marker(profile)
    b_marker = backend_marker(profile)
    return (
        "hdNodes.clear(); hdRoutes.clear(); hdKinds.clear();\n"
        + _targets(study)
        + _verify(options)
        + f"""
    String hdAfter=hdRouteReport.get();
    if (hdGpu && (!hdConfigured.equals(hdNodes.keySet()) || !hdBefore.equals(hdAfter)))
        throw new IllegalStateException("Active linear solver assignments changed during cuDSS solve");
    System.out.println("{r_marker}"+hdAfter);
    System.out.println("{b_marker}"+(hdGpu?"cudss":"cpu")+" direct_nodes="+hdNodes.size());
    """
        + cudss_options.marker(options, profile=profile)
    )


_COUNTS = ("references", "direct", "iterative", "unresolved", "segregated_steps", "direct_nodes")
_ROUTE_MARKER = "HYDRO_SOLVER_ROUTES="


def _validate_counts(report: dict) -> None:
    values = [report.get(k) for k in _COUNTS]
    if any(type(n) is not int or not 0 <= n <= 999_999_999 for n in values):
        raise ModelValidationError("Invalid solver backend route counts")
    total, direct, iterative, unresolved, segregated, unique = values
    if (
        direct + iterative + unresolved != total
        or segregated > total
        or unique > direct
        or bool(unique) != bool(direct)
        or not isinstance(report.get("sha256"), str)
        or not re.fullmatch("[a-f0-9]{64}", report["sha256"])
    ):
        raise ModelValidationError("Inconsistent solver backend routes")


def route_report(log: str, *, profile: ComsolVersionProfile = PROFILE_64) -> dict:
    """Read all active callers. Large trees omit only the inline routing table."""
    marker = route_marker(profile)
    rows = [s[len(marker) :] for s in log.splitlines() if s.startswith(marker)]
    parts = rows[0].split(" ") if len(rows) == 1 else []
    if len(parts) != 8 or any(not re.fullmatch("[0-9]{1,9}", p) for p in parts[:6]):
        raise ModelValidationError("Missing, duplicate or malformed solver backend route report")
    report = dict(zip(_COUNTS, map(int, parts[:6]), strict=True), sha256=parts[6])
    _validate_counts(report)
    if parts[7] == "-":
        return report
    try:
        if len(parts[7]) > 2048:
            raise ValueError("Route details exceed inline limit")
        data = base64.b64decode(parts[7], validate=True)
        if not data.endswith(b"\n") or hashlib.sha256(data).hexdigest() != report["sha256"]:
            raise ValueError("Invalid route digest")
        entries = []
        for line in data.decode("utf-8").splitlines():
            caller, target, kind = line.split("\t")
            if (
                len(caller.split("/")) not in (3, 4)
                or len(target.split("/")) != 3
                or caller.split("/")[:2] != target.split("/")[:2]
                or (not target.split("/")[-1] and kind != "unresolved")
                or kind not in ("direct", "iterative", "unresolved")
            ):
                raise ValueError("Unknown linear solver reference")
            entries.append(dict(caller=caller, target=target, kind=kind))
        if (
            len(entries) != report["references"]
            or len({e["caller"] for e in entries}) != len(entries)
            or any(
                sum(e["kind"] == k for e in entries) != report[k]
                for k in ("direct", "iterative", "unresolved")
            )
            or len({e["target"] for e in entries if e["kind"] == "direct"}) != report["direct_nodes"]
            or sum(e["caller"].count("/") == 3 for e in entries) != report["segregated_steps"]
        ):
            raise ValueError("Route totals differ")
    except ValueError as exc:
        raise ModelValidationError("Invalid solver backend route details") from exc
    return dict(report, assignments=entries)


def evidence_digest(cp: dict) -> str:
    """Bind this checkpoint to its actual solver readback, independent of quality checks."""
    keys = (
        "index",
        "sha256",
        "solver_backend",
        "solver_backend_direct_nodes",
        "solver_backend_evidence",
        "solver_backend_routes",
        "iterations",
    )
    if "seed_verified" in cp:
        keys += ("seed_verified", "seed_tag")
    keys += tuple(k for k in bdf_tolerance.KEYS if k in cp)
    if fixed_bdf.ORDER in cp:
        keys += (
            fixed_bdf.ORDER,
            "bdf_fixed_step_s",
            "fixed_step_verified",
            "logged_steps",
            "bdf1_startup_steps",
            "bdf1_steps",
            "bdf2_steps",
        )
    if solver_cores.KEY in cp:
        keys += (solver_cores.KEY, "solver_cores_evidence")
    if cudss_options.KEY in cp:
        keys += (cudss_options.KEY,)
    if restart_variables.KEY in cp:
        keys += (restart_variables.KEY,)
    if restart_fields.KEY in cp or restart_fields.RESULT in cp:
        keys += (restart_fields.KEY, restart_fields.RESULT)
    keys += tuple(k for k in (restart_fields.LIMITS, restart_fields.PIN) if k in cp)
    keys += tuple(
        k for k in (restart_history.KEY, restart_history.FEATURE, restart_history.PIN) if k in cp
    )
    if "bdf_initial_step_s" in cp:
        keys += (
            "bdf_initial_step_s",
            "initial_step_s",
            "bdf_steps_per_interval",
            "max_step_s",
            "first_accepted_step_s",
            "restart_initial_step_s",
        )
    try:
        data = json.dumps(
            [cp.get(k) for k in keys], sort_keys=True, separators=(",", ":"), allow_nan=False
        )
    except (TypeError, ValueError) as exc:
        raise ModelValidationError("Malformed solver backend evidence") from exc
    return hashlib.sha256(data.encode()).hexdigest()


def verify_routes(cp: dict, *, required: bool) -> None:
    evidence = cp.get("solver_backend_evidence")
    if "solver_backend_evidence" in cp and evidence not in ("settings_only", "cudss_log_and_settings"):
        raise ModelValidationError("Unknown solver backend evidence")
    if not required and "solver_backend_routes" not in cp and "solver_backend_sha256" not in cp:
        return
    routes = cp.get("solver_backend_routes")
    if (
        not isinstance(routes, dict)
        or not evidence
        or cp.get("solver_backend_sha256") != evidence_digest(cp)
    ):
        raise ModelValidationError("Missing or changed solver backend route evidence")
    _validate_counts(routes)
    if (
        routes["direct_nodes"] != cp.get("solver_backend_direct_nodes")
        or (cp.get("solver_backend") == "cudss" and (routes["unresolved"] or not routes["direct"]))
    ):
        raise ModelValidationError("Inconsistent solver backend route evidence")


def check_assignment(job: dict, stage: dict, routes: dict | None, previous: dict | None) -> None:
    """A single cuDSS sequence must retain the selected linear solvers across checkpoints."""
    if not routes or "solver" not in stage or job.get("solver_backend") != "cudss":
        return
    expected = job.get("solver_routes_sha256")
    if previous and previous.get("solver_backend_routes"):
        expected = previous["solver_backend_routes"]["sha256"]
    if expected is not None and routes["sha256"] != expected:
        raise ModelValidationError(
            "Selected solver backend routes differ from preflight or previous checkpoint"
        )


def dof_count(log: str, *, profile: ComsolVersionProfile = PROFILE_64) -> int | None:
    """An absent size is possible for solvers that cannot report their solution dimensions."""
    dofs_marker = re.escape(profile.solver_dofs_marker)
    sizes = re.findall(rf"(?m)^{dofs_marker}([1-9][0-9]{{0,9}})\r?$", log)
    return int(sizes[0]) if len(sizes) == 1 else None


def direct_count(
    log: str,
    backend: str,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> int:
    b_marker = backend_marker(profile)
    markers = [line for line in log.splitlines() if line.startswith(b_marker)]
    if len(markers) != 1:
        raise ModelValidationError("Missing or duplicate solver backend readback")
    match = re.fullmatch(
        rf"{re.escape(b_marker)}(cpu|cudss) direct_nodes=([0-9]{{1,9}})", markers[0]
    )
    if match is None or match[1] != backend or (backend == "cudss" and int(match[2]) == 0):
        raise ModelValidationError("Invalid solver backend readback or Direct node count")
    return int(match[2])


def control_lines(profile: ComsolVersionProfile = PROFILE_64) -> tuple[bytes, ...]:
    return (
        backend_marker(profile).encode("ascii"),
        route_marker(profile).encode("ascii"),
        profile.solver_dofs_marker.encode("ascii"),
        profile.checkpoint_times_marker.encode("ascii"),
        profile.bdf_restart_marker.encode("ascii"),
        bdf_tolerance.rtol_marker(profile).encode("ascii"),
        bdf_tolerance.ntol_marker(profile).encode("ascii"),
        bdf_tolerance.jacobian_marker(profile).encode("ascii"),
        fixed_bdf.order_marker(profile).encode("ascii"),
        restart_variables.marker(profile).encode("ascii"),
        restart_fields.marker(profile).encode("ascii"),
        restart_history.marker(profile).encode("ascii"),
        solver_cores.marker(profile).encode("ascii"),
        cudss_options.marker_prefix(profile).encode("ascii"),
    )


_CONTROL_LINES = control_lines(PROFILE_64)


def runtime_readback(
    progress: Path,
    backend: str,
    fallback: str,
    *,
    requested_cores: int | None = None,
    require_log: bool = False,
    profile: ComsolVersionProfile = PROFILE_64,
    solver_cores_mod: Any = solver_cores,
) -> tuple[str, str]:
    """Scan the whole private log once for the native banner and unique control lines."""
    if progress.is_symlink():
        raise ModelValidationError("Solver log redirected")
    if not progress.is_file():
        if require_log:
            raise ModelValidationError("Full solver log required to verify solver settings")
        solver_cores_mod.verify(requested_cores, fallback, None, profile=profile)
        return "settings_only", fallback
    evidence = "settings_only"
    observed = None
    controls: dict[bytes, str] = {}
    markers = control_lines(profile)
    at_start = True
    with progress.open("rb") as stream:
        while line := stream.readline(65536):
            first, at_start = at_start, line.endswith(b"\n")
            if not first:
                continue
            if requested_cores is not None and (at_start or len(line) < 65536):
                count = solver_cores_mod.native_count(line)
                if count is not None:
                    if count != requested_cores:
                        raise ModelValidationError(
                            f"Requested {requested_cores} cores, COMSOL used {count}"
                        )
                    observed = count
            if line.startswith(markers):
                key = line.partition(b"=")[0]
                if key in controls:
                    raise ModelValidationError(f"Duplicate solver readback {key.decode()}")
                if len(line) > 4096:
                    raise ModelValidationError(f"Oversized solver readback {key.decode()}")
                controls[key] = line.decode("utf-8", "replace").rstrip("\r\n")
            elif (
                b"cuDSS" in line
                and (at_start or len(line) < 65536)
                and re.fullmatch(
                    r"(?:正在使用\s*cuDSS。?|Using cuDSS\.?)",
                    line.decode("utf-8", "replace").strip(),
                )
            ):
                if backend != "cudss":
                    raise ModelValidationError("COMSOL reported cuDSS during a CPU stage")
                evidence = "cudss_log_and_settings"
    readback_text = "\n".join(controls.values())
    solver_cores_mod.verify(requested_cores, readback_text, observed, profile=profile)
    return evidence, readback_text


def runtime_evidence(
    progress: Path,
    backend: str,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> str:
    """Return the level of confirmation independently of the control records."""
    return runtime_readback(progress, backend, "", profile=profile)[0]


def _requires_gpu_routes(
    cp: dict,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    job: dict | None = None,
) -> bool:
    return (
        profile.version == "6.4"
        or (job is not None and "solver_routes_version" in job)
        or "solver_backend_routes" in cp
        or cp.get("solver_backend") == "cudss"
    )


def comparison_route(
    cp: dict,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    job: dict | None = None,
) -> tuple:
    """Require the active linear solver, including log confirmation of GPU execution."""
    if not _requires_gpu_routes(cp, profile=profile, job=job):
        backend = cp.get("solver_backend", "cpu")
        if backend != "cpu":
            raise ModelValidationError(
                "Comparison requires an active, resolved linear solver and verified backend"
            )
        return backend, None, cp.get("solver_dofs")
    routes = cp.get("solver_backend_routes")
    if (
        not routes
        or not routes.get("references")
        or routes.get("unresolved")
        or (
            cp.get("solver_backend") == "cudss"
            and cp.get("solver_backend_evidence") != "cudss_log_and_settings"
        )
    ):
        raise ModelValidationError(
            "Comparison requires an active, resolved linear solver and verified backend"
        )
    return cp["solver_backend"], routes, cp.get("solver_dofs")


def verify_saved_log(
    cp: dict,
    path: Path,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    job: dict | None = None,
    solver_cores_mod: Any = solver_cores,
) -> None:
    """Check actual solver selection and dimensions against a committed checkpoint."""
    require_routes = _requires_gpu_routes(cp, profile=profile, job=job)
    verify_routes(cp, required=require_routes)
    backend = cp.get("solver_backend", "cpu")
    routes = cp.get("solver_backend_routes")
    evidence, controls = runtime_readback(
        path,
        backend,
        "",
        requested_cores=cp.get(solver_cores.KEY),
        require_log=True,
        profile=profile,
        solver_cores_mod=solver_cores_mod,
    )
    bdf_tolerance.verify_marker(cp, controls, profile=profile)
    cudss_options.verify_marker(cp, controls, profile=profile)
    order_prefix = fixed_bdf.order_marker(profile)
    orders = [s for s in controls.splitlines() if s.startswith(order_prefix)]
    expected_orders = (
        [f"{order_prefix}{fixed_bdf.order(cp)}"] if fixed_bdf.ORDER in cp else []
    )
    if orders != expected_orders:
        raise ModelValidationError("Fixed BDF order readback differs from the accepted checkpoint")
    restart_variables.verify_marker(cp, controls, profile=profile)
    size = dof_count(controls, profile=profile)
    restart_fields.verify_saved(cp, controls, size, profile=profile)
    history = {k: cp[k] for k in (restart_history.KEY, restart_history.FEATURE) if k in cp}
    if restart_history.readback(cp, controls, profile=profile) != history:
        raise ModelValidationError("Saved restart history differs from the solver log")
    if require_routes:
        if (
            evidence != cp["solver_backend_evidence"]
            or direct_count(controls, backend, profile=profile) != routes["direct_nodes"]
            or route_report(controls, profile=profile) != routes
        ):
            raise ModelValidationError("Solver log differs from the accepted run")
    if size != cp.get("solver_dofs") or (
        size is None and profile.solver_dofs_marker in controls
    ):
        raise ModelValidationError("Solver log differs from the accepted run")
    if "saved_frames" in cp:
        cp_marker = profile.checkpoint_times_marker
        times = [s.partition("=")[2] for s in controls.splitlines() if s.startswith(cp_marker)]
        try:
            (row,) = times
            count, start, end = row.split()
            measured = (int(count), float(start), float(end))
        except ValueError as exc:
            raise ModelValidationError("Missing or invalid time evidence in solver log") from exc
        if measured != (cp["saved_frames"], cp["start_time_s"], cp["time_s"]):
            raise ModelValidationError("Time evidence differs from the accepted checkpoint")
        restart_marker = profile.bdf_restart_marker
        restart = [s for s in controls.splitlines() if s.startswith(restart_marker)]
        expected_restart = (
            [f"{restart_marker}consistent_off"]
            if cp.get("bdf_restart_consistent") == "off"
            else []
        )
        if restart != expected_restart:
            raise ModelValidationError(
                "Restart consistency evidence differs from the accepted checkpoint"
            )
