"""Recognize explicit COMSOL log symptoms and suggest non-mutating recovery checks."""

from __future__ import annotations

import math
import re
from typing import Any, NamedTuple

from .safety import (
    ERR_COMSOL_CONNECTION_FAILED,
    ERR_INSUFFICIENT_RESOURCES,
    ERR_LICENSE_CHECK_FAILED,
    ERR_LICENSE_UNAVAILABLE,
    ERR_MCP_VERSION_MISMATCH,
    ERR_SOLVER_FAILED,
    ERR_TIMEOUT_EXCEEDED,
)


class _Rule(NamedTuple):
    pattern: str
    action: str
    suggestion: str


# Earlier entries take precedence when a later solver failure is also reported.
_RULES = {
    "disk_full": _Rule(
        r"\b(?:no space left on device|disk (?:is )?full|not enough (?:free )?space on "
        r"(?:the )?disk|insufficient disk space)\b|\[(?:Errno 28|WinError 112)\]"
        r"|磁盘(?:可用)?空间不足|磁盘已满|设备上没有剩余空间",
        "free_disk_space",
        "Check free space on the temporary, checkpoint and output volumes. "
        "Preserve completed checkpoints and preview recovery after freeing space.",
    ),
    "empty_selection": _Rule(
        r"\b(?:empty (?:entity |domain |boundary )?selection|selection is empty|"
        r"no (?:entities|domains|boundaries) (?:are |were )?selected)\b"
        r"|选择(?:集)?为空|(?:未|没有)选择(?:任何)?(?:实体|域|边界)",
        "check_selections",
        "Inspect the affected feature's selection after geometry build. "
        "Verify the entity dimension and selected IDs.",
    ),
    "undefined_material_property": _Rule(
        r"\b(?:undefined|missing) material propert(?:y|ies)\b"
        r"|\bmaterial property [^\r\n.]{1,60} is (?:undefined|not defined|missing)\b"
        r"|(?:未定义|缺少)[^\r\n。]{0,100}?材料属性|材料属性[^\r\n。]{0,60}?未定义",
        "check_materials",
        "Check material coverage on the affected domains and define each required property "
        "with the correct units.",
    ),
    "undefined_variable": _Rule(
        r"\bundefined variable\b|\bvariable [^\r\n]{1,60} is (?:undefined|not defined)\b"
        r"|未定义(?:的)?变量|变量[^\r\n。]{0,60}?未定义",
        "check_variables",
        "Inspect the reported expression, variable name and component scope. "
        "Check that the variable is defined on the selected entities.",
    ),
    "conflicting_constraints": _Rule(
        r"\b(?:conflicting|inconsistent|contradictory) (?:pointwise )?(?:unidirectional )?"
        r"(?:constraints?|boundary conditions?)\b|(?:约束|边界条件)(?:相互|存在)?(?:冲突|不一致)"
        r"|(?:冲突|不一致)的(?:约束|边界条件)",
        "check_constraints",
        "Compare the active constraints and boundary selections on shared entities, "
        "including intersections of inlets and walls.",
    ),
    "singular_matrix": _Rule(
        r"(?<!non-)(?<!not a )\b(?:singular matrix|matrix is singular)\b"
        r"|(?<!非)奇异矩阵|矩阵(?:为|是)?奇异",
        "check_constraints",
        "Locate the reported empty equations or unconstrained variables. "
        "Check domain connectivity, reference conditions and material coefficients.",
    ),
    "repeated_error_test_failure": _Rule(
        r"\b(?:repeated error test failures?|error test failed repeatedly)\b"
        r"|重复误差测试失败|误差测试(?:重复|反复|多次)失败",
        "review_time_steps",
        "Check initial values and abrupt load or boundary changes at the failure time. "
        "For automatic BDF restarts, preview a tighter step cap before retrying.",
    ),
}

_SOLVER_PATTERNS = {
    "nonlinear_nonconvergence": (
        r"非线性求解器不收敛|nonlinear solver (?:did not converge|failed to converge)"
    ),
    "ill_conditioned_preconditioner": r"病态预条件器|ill[- ]conditioned preconditioner",
    "iteration_limit": (
        r"达到最大(?:中间|分离式|非线性)?迭代次数|maximum number of "
        r"(?:intermediate |segregated |nonlinear )?iterations (?:was )?reached"
    ),
}


def recovery_action(symptoms: list[str]) -> str | None:
    """Return a specific action, preserving the job's existing fallback for older symptoms."""
    return next((rule.action for key, rule in _RULES.items() if key in symptoms), None)


def diagnose(code: str, message: str) -> dict[str, Any] | None:
    """Preserve the original error code and only classify symptoms present in the log."""
    if code == ERR_MCP_VERSION_MISMATCH:
        return {"symptoms": ["mcp_version_mismatch"]}
    if code == ERR_TIMEOUT_EXCEEDED:
        return {"symptoms": ["timeout"]}
    if code in (ERR_LICENSE_CHECK_FAILED, ERR_LICENSE_UNAVAILABLE):
        return {"symptoms": [code.lower()]}
    if code == ERR_INSUFFICIENT_RESOURCES:
        symptoms = ["insufficient_resources"]
    elif "BDF limits require automatic" in message or "Requires free BDF" in message:
        return {"symptoms": ["bdf_settings_conflict"]}
    elif "java.lang.UnsatisfiedLinkError" in message or "A JNI error has occurred" in message:
        return {"symptoms": ["jvm_startup_failure"]}
    elif code == ERR_SOLVER_FAILED:
        symptoms = [k for k, p in _SOLVER_PATTERNS.items() if re.search(p, message, re.I)]
    elif code == ERR_COMSOL_CONNECTION_FAILED:
        symptoms = []
    else:
        return None

    suggestions = []
    for key, rule in _RULES.items():
        if code != ERR_SOLVER_FAILED and key != "disk_full":
            continue
        if re.search(rule.pattern, message, re.I):
            symptoms.append(key)
            suggestions.append(rule.suggestion)
    if not symptoms:
        return None
    result: dict[str, Any] = {"symptoms": symptoms}
    if suggestions:
        result["suggestions"] = suggestions
    if code == ERR_SOLVER_FAILED:
        match = re.search(
            r"(?im)^\s*(?:时间|Time)\s*[:：]\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)\s*s\b",
            message,
        )
        if match and math.isfinite(t := float(match[1])):
            result["time_s"] = t
    return result
