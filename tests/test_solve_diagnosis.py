"""Offline bilingual diagnostics from synthetic worker errors."""

import pytest

from hydro_disturb_bench.mcp.solve_diagnosis import diagnose, recovery_action


@pytest.mark.parametrize(
    "symptom,action,en,zh",
    [
        ("singular_matrix", "check_constraints", "Singular matrix.", "矩阵奇异。"),
        ("undefined_variable", "check_variables", "Undefined variable.", "未定义变量。"),
        (
            "undefined_material_property",
            "check_materials",
            "Undefined material property 'rho' required by Fluid Properties 1.",
            "未定义“流体属性 1”所需的材料属性“rho”。",
        ),
        (
            "empty_selection",
            "check_selections",
            "No entities selected.",
            "几何构建后选择为空。",
        ),
        (
            "conflicting_constraints",
            "check_constraints",
            "Inconsistent pointwise unidirectional constraints found.",
            "边界条件相互冲突。",
        ),
        (
            "repeated_error_test_failure",
            "review_time_steps",
            "Repeated error test failures. May have reached a singularity.",
            "重复误差测试失败，可能已达到奇点。",
        ),
        ("disk_full", "free_disk_space", "No space left on device", "磁盘空间不足。"),
    ],
)
def test_bilingual_specific_action(symptom, action, en, zh):
    for message in (en.upper() + "\nTime: 1.5625E-2 s", zh + "\r\n时间：0.015625 s。"):
        diagnosis = diagnose("SOLVER_FAILED", message)
        assert diagnosis["symptoms"] == [symptom]
        assert diagnosis["time_s"] == 0.015625
        assert recovery_action(diagnosis["symptoms"]) == action
        assert len(diagnosis["suggestions"]) == 1 and diagnosis["suggestions"][0]


def test_specific_symptoms_supplement_existing_solver_diagnostics_in_order():
    message = (
        "Nonlinear solver did not converge.\nMaximum number of iterations reached.\n"
        "Singular matrix.\nUndefined material property.\nIll-conditioned preconditioner.\n"
        "Singular matrix.\nEmpty selection."
    )
    diagnosis = diagnose("SOLVER_FAILED", message)
    assert diagnosis["symptoms"] == [
        "nonlinear_nonconvergence",
        "ill_conditioned_preconditioner",
        "iteration_limit",
        "empty_selection",
        "undefined_material_property",
        "singular_matrix",
    ]
    assert len(diagnosis["suggestions"]) == 3
    assert recovery_action(diagnosis["symptoms"]) == "check_selections"


@pytest.mark.parametrize(
    "code,message,expected",
    [
        ("INSUFFICIENT_RESOURCES", "Insufficient memory", "insufficient_resources"),
        ("LICENSE_CHECK_FAILED", "Disk full", "license_check_failed"),
        ("LICENSE_UNAVAILABLE", "Singular matrix.", "license_unavailable"),
        ("TIMEOUT_EXCEEDED", "Undefined variable.", "timeout"),
        ("MCP_VERSION_MISMATCH", "", "mcp_version_mismatch"),
        ("SOLVER_FAILED", "BDF limits require automatic steps", "bdf_settings_conflict"),
        ("COMSOL_CONNECTION_FAILED", "A JNI error has occurred", "jvm_startup_failure"),
        ("SOLVER_FAILED", "达到最大分离式迭代次数。\n时间：15 ms。", "iteration_limit"),
        (
            "SOLVER_FAILED",
            "Nonlinear solver did not converge.\nTime: 1e900 s",
            "nonlinear_nonconvergence",
        ),
    ],
)
def test_old_responses_keep_their_shape_and_action_priority(code, message, expected):
    assert diagnose(code, message) == {"symptoms": [expected]}
    assert recovery_action([expected]) is None


@pytest.mark.parametrize("message", ["[Errno 28] write", "[WinError 112] 写入失败", "Disk full"])
def test_disk_full_is_more_specific_than_resource_error(message):
    result = diagnose("INSUFFICIENT_RESOURCES", message)
    assert result["symptoms"] == ["insufficient_resources", "disk_full"]
    assert recovery_action(result["symptoms"]) == "free_disk_space"
    assert diagnose("COMSOL_CONNECTION_FAILED", message)["symptoms"] == ["disk_full"]


@pytest.mark.parametrize(
    "code,message",
    [
        ("MODEL_VALIDATION_FAILED", "Undefined variable."),
        ("COMSOL_CONNECTION_FAILED", "Singular matrix."),
        ("SOLVER_FAILED", "May have reached a singularity.\nTime: 0.015625 s"),
        ("SOLVER_FAILED", "Non-singular system. Selection count 0. Disk usage 98%."),
        ("SOLVER_FAILED", "Non-singular matrix. 非奇异矩阵。"),
        ("SOLVER_FAILED", "Error test failed once. Time: 0.1 s"),
    ],
)
def test_unconfirmed_causes_are_not_assigned(code, message):
    assert diagnose(code, message) is None
