"""Plan segregated batches and check changes between successive stationary solutions."""

from __future__ import annotations

import math

from .errors import ModelValidationError


def batches(counts: list[int], solver: str, backend: str, *, seeded: bool = False) -> list[dict]:
    """COMSOL reads the segregated iteration count as a signed Java int."""
    if not isinstance(counts, list) or not counts or any(
        type(n) is not int or not 1 <= n <= 2**31 - 1 for n in counts
    ):
        raise ValueError("Provide positive segregated iteration counts up to 2147483647")
    return [
        dict(solver=solver, iterations=n, seed=seeded or i > 0, solver_backend=backend)
        for i, n in enumerate(counts)
    ]


def enabled(checks: list[dict]) -> bool:
    return any("max_batch_change" in c for c in checks)


def validate(plan: list[dict], checks: list[dict]) -> None:
    if not enabled(checks):
        return
    stages = [s for s in plan if "iterations" in s]
    first = len(plan) - len(stages)
    if (
        len(stages) < 2
        or plan[first:] != stages
        or any("study" not in s for s in plan[:first])
        or any(
            not s.get("solver")
            or s["solver"] != stages[0].get("solver")
            or type(s["iterations"]) is not int
            or not 1 <= s["iterations"] <= 2**31 - 1
            or s.get("seed") is not (i > 0)
            or "times" in s
            for i, s in enumerate(stages)
        )
    ):
        raise ValueError("max_batch_change requires at least two successive stationary_batches")
    if any("max_abs_step" in c for c in checks):
        raise ValueError("max_abs_step compares time frames, not stationary batches")


def preview(plan: list[dict], completed: int) -> dict:
    if not plan or "iterations" not in plan[-1]:
        return {}
    return {
        "remaining_stationary_batches": [
            s["iterations"] for s in plan[completed:] if "iterations" in s
        ]
    }


def _comparison(value: float, prior: dict | None, limit: float, final: bool) -> dict:
    previous = prior["last"] if prior is not None else None
    delta = abs(value - previous) if previous is not None else None
    if delta is not None and not math.isfinite(delta):
        raise ValueError("Nonfinite batch change")
    return dict(
        previous=previous,
        absolute=delta,
        limit=limit,
        final=final,
        within_limit=delta <= limit if delta is not None else None,
    )


def assess_changes(checks: list[dict], report: dict, prior: dict | None, *, final: bool) -> None:
    """Ordinary bounds apply every batch. A change limit gates only the last batch."""
    previous = {row["name"]: row for row in prior["checks"]} if prior else {}
    for check, item in zip(checks, report["checks"], strict=True):
        if "max_batch_change" not in check or not item["passed"]:
            continue
        old = previous.get(check["name"])
        if item["frames"] != 1 or (
            (prior is not None or final)
            and (
                not old
                or old.get("passed") is not True
                or old.get("unit") != item["unit"]
                or old.get("frames") != 1
            )
        ):
            raise ModelValidationError("Expected matching single-frame stationary batch results")
        limit = check["max_batch_change"]
        try:
            change = _comparison(item["last"], old, limit, final)
        except (ValueError, OverflowError):
            failure = dict(reason="nonfinite_batch_change", frame=1, value=None, limit=limit)
        else:
            item["batch_change"] = change
            if not final or change["within_limit"] is True:
                continue
            failure = dict(
                reason="max_batch_change", frame=1, value=change["absolute"], limit=limit
            )
        item["failures"].append(failure)
        item["passed"] = report["passed"] = False


def consistent(check: dict, item: dict, previous: dict | None, *, final: bool) -> bool:
    """Recompute the accepted comparison even when the saved digest is intact."""
    if "max_batch_change" not in check:
        return "batch_change" not in item
    stored = item.get("batch_change")
    if not isinstance(stored, dict) or item["frames"] != 1 or (final and previous is None):
        return False
    try:
        expected = _comparison(item["last"], previous, check["max_batch_change"], final)
    except (ValueError, OverflowError):
        return False
    return (
        stored == expected
        and stored["final"] is final
        and stored["within_limit"] is expected["within_limit"]
        and not any(isinstance(stored[k], bool) for k in ("absolute", "previous", "limit"))
        and (not final or expected["within_limit"] is True)
    )
