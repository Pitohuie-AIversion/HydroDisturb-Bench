"""Recover an interrupted restart search from rejected measurements, never from rejected MPH files."""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

from . import (
    adaptive_restart,
    bdf_steps,
    bdf_tolerance,
    checkpoint_series,
    cudss_options,
    fixed_bdf,
    quality_reader,
    reference_run,
    restart_fields,
    restart_history,
    restart_minimization,
    restart_variables,
    solver_backend,
    solver_cores,
)
from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import ComsolError, ModelValidationError
from .file_transactions import compute_file_hash
from .restart_plan import SEARCH_KEYS, fixed_sampling, trial_limit


def _extended_stage(stage: dict, checks: list, trials: list, extension: dict) -> dict:
    """Only add proposals beyond an exhausted budget. Never reinterpret prior observations."""
    if not isinstance(extension, dict) or len(trials) != trial_limit(stage):
        raise ValueError("extend_restart_search requires an exhausted restart trial budget")
    name = next(
        (k for k, key in SEARCH_KEYS.items() if set(extension) == {key, "max_trials"}), None
    )
    additional = extension.get("max_trials")
    if not name or type(additional) is not int or not 1 <= additional <= 4:
        raise ValueError("Specify one restart search metric and an integer max_trials of 1 to 4")
    key = SEARCH_KEYS[name]
    current = next((k for k in SEARCH_KEYS if k in stage), None)
    if current and (name != current or extension[key] != stage[current][key]):
        raise ValueError("Keep the original search policy and metric when increasing its budget")
    if not current and name == restart_minimization.POLICY:
        raise ValueError("Only an existing minimization search may extend its minimization budget")
    policy = {key: extension[key], "max_trials": stage.get(name, {}).get("max_trials", 0) + additional}
    proposed = {**stage, name: policy}
    adaptive_restart.validate_search(proposed, checks)
    if not adaptive_restart.next_choice(proposed, trials, checks):
        raise ValueError("No new candidate within the measured restart intervals")
    return proposed


def recovery_hint(j: dict) -> dict:
    """Cheap status hints only. Log and reference verification belongs to preflight."""
    n = len(j["checkpoints"])
    trials = j.get("pending_restart_trials") or j.get("failed_restart_trials")
    if not 0 < n < len(j["plan"]) or not isinstance(trials, list) or not trials:
        return {}
    stage = j["plan"][n]
    if not stage.get("restart_choices"):
        return {}
    count = len(trials)
    hint: dict[str, Any] = dict(
        completed_trials=count, next_trial=None, remaining_trials=0, continue_available=False
    )
    result: dict[str, Any] = {"restart_trials": hint}
    checks = j.get("quality_checks") or []
    try:
        if (
            not j.get("reference_job_id")
            or j.get("stage_index") != n + 1
            or not all(
                t.get("passed") is False
                and t.get("input_sha256") == j["checkpoints"][-1]["sha256"]
                and adaptive_restart.history_matches(stage, t)
                and t.get(restart_history.FEATURE) == trials[0].get(restart_history.FEATURE)
                and restart_fields.FAILURES not in t
                and not restart_fields.failures(stage, t)
                for t in trials
            )
            or (j.get("failed_quality") and not adaptive_restart.retryable(j["failed_quality"]))
        ):
            return result
        limit = trial_limit(stage)
        if count < limit and adaptive_restart.next_choice(stage, trials, checks):
            hint.update(next_trial=count + 1, remaining_trials=limit - count, continue_available=True)
        elif count == limit and 2 <= count < 6:
            options = []
            for name, key in SEARCH_KEYS.items():
                for check in checks:
                    if "max_first_new_error" not in check or "max_abs_error" not in check:
                        continue
                    option = {key: check["name"], "max_trials": 6 - count}
                    try:
                        _extended_stage(stage, checks, trials, option)
                    except ValueError:
                        continue
                    options.append(option)
            if options:
                result["restart_search_extensions"] = options
    except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError, ModelValidationError):
        return result
    return result


def _digest(value) -> str:
    data = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _log(d: Path, attempt: int, number: int, ordinal: int) -> Path:
    path = d / f"attempt-{attempt}-stage-{number}-trial-{ordinal}.log"
    if path.is_symlink() or not path.is_file() or path.resolve().parent != d.resolve():
        raise ModelValidationError("Missing or unsafe restart trial log")
    return path


def _verify_sample(
    path: Path,
    j: dict,
    stage: dict,
    trial: dict,
    reference: dict,
    *,
    terminal_report: dict | None = None,
    allow_prior_pass: bool = False,
    profile: ComsolVersionProfile = PROFILE_64,
    quality_reader_mod: Any = quality_reader,
) -> str:
    previous = j["checkpoints"][-1]
    backend = stage.get("solver_backend", "cpu")
    _, controls = solver_backend.runtime_readback(
        path,
        backend,
        "",
        requested_cores=stage.get(solver_cores.KEY),
        require_log=True,
        profile=profile,
    )
    require_routes = (
        profile.version == "6.4"
        or "solver_routes_version" in j
        or "solver_backend_routes" in previous
        or backend == "cudss"
        or solver_backend.route_marker(profile) in controls
    )
    if require_routes:
        routes = solver_backend.route_report(controls, profile=profile)
        if routes["direct_nodes"] != solver_backend.direct_count(controls, backend, profile=profile) or (
            backend == "cudss" and (routes["unresolved"] or not routes["direct"])
        ):
            raise ModelValidationError("Inconsistent restart trial solver route")
        solver_backend.check_assignment(j, stage, routes, previous)
    bdf_tolerance.verify_marker(stage, controls, profile=profile)
    cudss_options.verify_marker(stage, controls, profile=profile)
    restart_variables.verify_marker(stage, controls, profile=profile)
    record = checkpoint_series.checkpoint_times(stage, controls, profile=profile)
    record.update(restart_history.readback(stage, controls, profile=profile))
    record.update(
        restart_fields.readback(
            stage, controls, solver_backend.dof_count(controls, profile=profile), profile=profile
        )
    )
    if "bdf_fixed_step_s" in stage:
        record.update(fixed_bdf.verify(stage, path, profile=profile))
    else:
        diagnostics: dict[str, Any] = {}
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            record["logged_steps"] = bdf_steps.logged_steps(
                stream, restart_diagnostics=diagnostics, profile=profile
            )
        record["bdf_restart_diagnostics"] = diagnostics
    qr_kwargs: dict[str, Any] = {"stage": stage, "reference": reference}
    if profile is not PROFILE_64 and quality_reader_mod is quality_reader:
        qr_kwargs["profile"] = profile
    quality = quality_reader_mod.check_result(
        j["quality_checks"],
        path,
        "",
        record["saved_frames"],
        previous["quality"],
        **qr_kwargs,
    )
    quality = restart_fields.assess(stage, record, quality)
    if quality["passed"]:
        if not allow_prior_pass:
            raise ModelValidationError("Only retryable reference errors may be carried across attempts")
    elif not adaptive_restart.retryable(quality) or terminal_report is not None:
        if not terminal_report or _digest(quality) != _digest(terminal_report):
            raise ModelValidationError("Only retryable reference errors may be carried across attempts")
        if any(item["finite_frames"] != record["saved_frames"] for item in quality["checks"]):
            raise ModelValidationError("Rejected time series must be finite")
    peak = trial.get("peak_working_set_bytes")
    if peak is not None and (type(peak) is not int or peak < 1):
        raise ModelValidationError("Invalid trial memory sample")
    record["peak_working_set_bytes"] = peak
    if restart_minimization.POLICY in stage:
        record["sha256"] = trial["output_sha256"]
        if not re.fullmatch("[0-9a-fA-F]{64}", record["sha256"]):
            raise ModelValidationError("Invalid rejected trial output digest")
    expected = adaptive_restart.trial_record(stage, record, quality, previous["sha256"])
    if _digest(expected) != _digest(trial):
        raise ModelValidationError("Restart trial differs from its candidate, input or measured errors")
    if "series_sha256" in quality:
        return quality["series_sha256"]
    with path.open("rb") as stream:
        rows = reference_run.read_metrics(
            stream, len(j["quality_checks"]), record["saved_frames"], profile=profile
        )
    return reference_run.series_digest(stage, j["quality_checks"], rows)


def _evidence(j: dict, n: int, attempts: list, hashes: list, trials: list) -> str:
    return _digest(
        [
            j["source_sha256"],
            j["checkpoints"][n - 1]["sha256"],
            j["reference"],
            j["quality_checks"],
            j["plan"][n],
            attempts,
            hashes,
            trials,
        ]
    )


def bind(digest: str) -> dict:
    return {"restart_trial_evidence_version": 1, "restart_trial_evidence_sha256": digest}


def clear(j: dict) -> None:
    j.pop("restart_trial_resume", None)
    j.pop("restart_trial_evidence_version", None)
    j.pop("restart_trial_evidence_sha256", None)


def record_evidence(j: dict, trials: list, hashes: list) -> dict:
    """Bind each new observation in the same state update that makes it recoverable."""
    attempts = list(j.get("restart_trial_resume", {}).get("attempts", []))
    attempts.extend([j["attempt"]] * (len(trials) - len(attempts)))
    return bind(_evidence(j, len(j["checkpoints"]), attempts, hashes, trials))


def _receipt(j: dict, attempts: list, hashes: list, trials: list, *, n: int | None = None) -> dict:
    if n is None:
        n = len(j["checkpoints"])
    stage = j["plan"][n]
    return {
        "stage_index": n + 1,
        "completed_trials": len(trials),
        "next_candidate": adaptive_restart.next_choice(stage, trials, j["quality_checks"]),
        "attempts": attempts,
        "log_sha256": hashes,
        "evidence_sha256": _evidence(j, n, attempts, hashes, trials),
    }


def _validate(
    d: Path,
    j: dict,
    reference: dict,
    trials: list,
    *,
    worker: bool,
    inspect_rejections: bool = False,
    profile: ComsolVersionProfile = PROFILE_64,
    quality_reader_mod: Any = quality_reader,
) -> tuple[dict, list[str]]:
    n = len(j["checkpoints"])
    stage = checkpoint_series.stage_grid(j["plan"], n)
    attempt = j["attempt"]
    if (
        type(attempt) is not int
        or attempt < 1
        or not isinstance(trials, list)
        or not 1 <= len(trials) <= trial_limit(stage)
        or type(j.get("stage_index")) is not int
        or j["stage_index"] != n + 1
    ):
        raise ModelValidationError("Invalid interrupted restart stage or trial count")
    old = j.get("restart_trial_resume")
    attempts = list(old["attempts"]) if old is not None else []
    prefix = len(attempts)
    if (
        any(type(a) is not int or not 1 <= a < attempt for a in attempts)
        or attempts != sorted(attempts)
        or prefix > len(trials)
        or (old is not None and not prefix)
        or (worker and prefix != len(trials))
    ):
        raise ModelValidationError("Invalid restart trial attempt history")
    attempts.extend([attempt] * (len(trials) - prefix))
    hashes, series = [], []
    stopped = (
        inspect_rejections
        and not worker
        and prefix < len(trials)
        and j.get("state") == "failed"
        and j.get("job_error_code") == "RESULT_QUALITY_FAILED"
    )
    report = j.get("failed_quality") if stopped else None
    prior_pass = (
        restart_minimization.POLICY in stage
        and isinstance(report, dict)
        and report.get("passed") is False
        and not adaptive_restart.retryable(report)
        and trials[-1].get("passed") is False
    )
    for i, trial in enumerate(trials):
        choice = adaptive_restart.next_choice(stage, trials[:i], j["quality_checks"])
        allow_pass = prior_pass and prefix <= i < len(trials) - 1
        if not choice or (trial["passed"] is not False and not allow_pass):
            raise ModelValidationError("Cannot reuse a completed, passing or inconsistent restart search")
        if (
            not adaptive_restart.history_matches(stage, trial)
            or trial.get(restart_history.FEATURE) != trials[0].get(restart_history.FEATURE)
        ):
            raise ModelValidationError("Inconsistent restart history field or feature across trials")
        path = _log(d, attempts[i], n + 1, i + 1)
        hashes.append(compute_file_hash(path))
        series.append(
            _verify_sample(
                path,
                j,
                {**stage, **choice},
                trial,
                reference,
                terminal_report=report if i + 1 == len(trials) else None,
                allow_prior_pass=allow_pass,
                profile=profile,
                quality_reader_mod=quality_reader_mod,
            )
        )
        if i + 1 == prefix and _digest(old) != _digest(
            _receipt(j, attempts[:prefix], hashes, trials[:prefix])
        ):
            raise ModelValidationError("Previously verified restart evidence changed")
    receipt = _receipt(j, attempts, hashes, trials)
    if "restart_trial_evidence_version" in j or "restart_trial_evidence_sha256" in j:
        version = j.get("restart_trial_evidence_version")
        if (
            type(version) is not int
            or version != 1
            or j.get("restart_trial_evidence_sha256") != receipt["evidence_sha256"]
        ):
            raise ModelValidationError("Recorded restart trial evidence changed")
    return receipt, series


def rejected_window(
    d: Path,
    job: dict,
    reference: dict,
    ordinal: int,
    metric: int,
    offset: int,
    limit: int,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    quality_reader_mod: Any = quality_reader,
) -> tuple[dict, list[dict], int]:
    """Verify a terminal rejection even when no candidate remains for resume_job."""
    if not job.get("restart_trial_evidence_sha256"):
        raise ModelValidationError("No pinned log evidence for the rejected restart trials")
    trials = job["failed_restart_trials"]
    if trials[ordinal - 1]["passed"] is not False:
        raise ModelValidationError("Select a rejected restart trial")
    receipt, series = _validate(
        d,
        job,
        reference,
        trials,
        worker=False,
        inspect_rejections=True,
        profile=profile,
        quality_reader_mod=quality_reader_mod,
    )
    n = len(job["checkpoints"])
    check = job["quality_checks"][metric]
    index = ordinal - 1
    trial = trials[index]
    stage = checkpoint_series.stage_grid(job["plan"], n)
    stage.update(adaptive_restart.next_choice(stage, trials[:index], job["quality_checks"]))
    attempt = receipt["attempts"][index]
    path = _log(d, attempt, n + 1, ordinal)
    times = stage["times"]
    base = checkpoint_series.time_grid(job).starts[n]
    with path.open("rb") as stream:
        values = reference_run.verified_window(
            stream,
            stage,
            job["quality_checks"],
            len(times),
            series[index],
            metric,
            offset,
            limit,
            profile=profile,
        )
    if compute_file_hash(path) != receipt["log_sha256"][index]:
        raise ModelValidationError("Rejected trial log changed during inspection")
    rows = []
    for i, value in enumerate(values, start=offset):
        target = reference["rows"][check["name"]][base + i]
        delta = value - target
        if not math.isfinite(delta):
            raise ModelValidationError("Invalid signed error")
        row = dict(
            frame=i + 1,
            global_frame=base + i + 1,
            time_s=times[i],
            value=value,
            reference_value=target,
            signed_error=delta,
        )
        if "bdf_fixed_step_s" in stage:
            step = round((times[i] - times[0]) / stage["bdf_fixed_step_s"])
            order = 1 if step <= trial["bdf1_startup_steps"] else fixed_bdf.order(stage)
            row.update(solver_step=step, bdf_order=order if step else None)
        rows.append(row)
    info = dict(
        job_id=job["job_id"],
        stage_index=n + 1,
        trial_index=ordinal,
        attempt=attempt,
        accepted=False,
        passed=False,
        metric_name=check["name"],
        unit=check.get("unit"),
        input_sha256=trial["input_sha256"],
        solver_backend=stage.get("solver_backend", "cpu"),
        shared_first_frame=True,
        first_new_frame=2,
        time_basis="requested_grid",
        series_sha256=series[index],
        trial_log_sha256=receipt["log_sha256"][index],
        reference_job_id=reference["receipt"]["job_id"],
        reference_series_sha256=reference["receipt"]["series_sha256"],
        **fixed_sampling(stage, trial.get("bdf1_startup_steps")),
    )
    for key in (
        "logged_steps",
        "bdf_fixed_step_s",
        "fixed_step_verified",
        "bdf1_startup_steps",
        "bdf2_steps",
        "bdf1_steps",
        fixed_bdf.ORDER,
        restart_variables.KEY,
        restart_fields.RESULT,
        restart_fields.FAILURES,
        restart_history.KEY,
        restart_history.FEATURE,
    ):
        if key in trial:
            info[key] = trial[key]
    if restart_fields.LIMITS in stage:
        info[restart_fields.LIMITS] = stage[restart_fields.LIMITS]
    if restart_history.PIN in stage:
        info[restart_history.PIN] = stage[restart_history.PIN]
    return info, rows, len(times)


def prepare(
    d: Path,
    j: dict,
    reference: dict | None,
    *,
    worker: bool = False,
    extension: dict | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
    quality_reader_mod: Any = quality_reader,
) -> dict:
    """Reconstruct the ordered search twice, before submission and after queueing."""
    n = len(j["checkpoints"])
    trials = j.get("pending_restart_trials") or j.get("failed_restart_trials")
    if (
        not reference
        or not trials
        or not 0 < n < len(j["plan"])
        or not j["plan"][n].get("restart_choices")
    ):
        raise ValueError(
            "Trial reuse requires an unfinished reference-checked restart with recorded rejections"
        )
    try:
        receipt, _ = _validate(
            d,
            j,
            reference,
            trials,
            worker=worker,
            profile=profile,
            quality_reader_mod=quality_reader_mod,
        )
    except (
        ComsolError,
        OSError,
        ValueError,
        TypeError,
        LookupError,
        ArithmeticError,
        AttributeError,
    ) as exc:
        raise ModelValidationError(f"Cannot verify interrupted restart trials: {exc}") from exc
    if extension is not None:
        j["plan"][n] = _extended_stage(j["plan"][n], j["quality_checks"], trials, extension)
        receipt = _receipt(j, receipt["attempts"], receipt["log_sha256"], trials)
    if not receipt["next_candidate"]:
        raise ValueError(
            "No remaining candidate. Check recovery.restart_search_extensions or replace the list"
        )
    return receipt


def restore(
    d: Path,
    j: dict,
    reference: dict | None,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    quality_reader_mod: Any = quality_reader,
) -> list:
    if j.get("pending_restart_trials") or (
        j.get("failed_restart_trials") and "restart_trial_resume" not in j
    ):
        raise ModelValidationError("Inconsistent queued restart trial history")
    if "restart_trial_resume" not in j:
        return []
    prepare(
        d,
        j,
        reference,
        worker=True,
        profile=profile,
        quality_reader_mod=quality_reader_mod,
    )
    return list(j["failed_restart_trials"])


def verify_logs(d: Path, cp: dict, job: dict) -> None:
    """Recheck the pinned rejected logs before committing or reusing the winning checkpoint."""
    if "restart_trial_resume" not in cp:
        return
    try:
        receipt = cp["restart_trial_resume"]
        attempts = receipt["attempts"]
        index = cp["index"]
        if type(index) is not int or not 2 <= index <= len(job["plan"]):
            raise ValueError("Invalid resumed trial checkpoint index")
        if (
            receipt["stage_index"] != cp["index"]
            or not 0 < len(attempts) < len(cp["restart_trials"])
            or len(attempts) != receipt["completed_trials"]
            or any(type(a) is not int or not 1 <= a < cp["attempt"] for a in attempts)
            or attempts != sorted(attempts)
            or any(t["passed"] is not False for t in cp["restart_trials"][: len(attempts)])
            or [compute_file_hash(_log(d, a, cp["index"], i)) for i, a in enumerate(attempts, 1)]
            != receipt["log_sha256"]
        ):
            raise ValueError("Inconsistent trial receipt")
        hashes = receipt["log_sha256"]
        prefix = cp["restart_trials"][: receipt["completed_trials"]]
        expected = _receipt(job, attempts, hashes, prefix, n=index - 1)
        if _digest(receipt) != _digest(expected):
            raise ValueError("Resumed trial receipt no longer matches the job plan")
    except (OSError, ValueError, TypeError, LookupError, AttributeError, ArithmeticError) as exc:
        raise ModelValidationError("Cannot verify resumed restart trial logs") from exc
