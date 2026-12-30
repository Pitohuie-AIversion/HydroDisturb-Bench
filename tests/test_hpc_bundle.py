"""Unit and integration tests for Milestone 2: ``comsol_mcp_core.hpc_bundle``."""

from __future__ import annotations

import json
import subprocess
import sys
import types
import zipfile
from pathlib import Path

import pytest

from comsol_mcp_core.compatibility import PROFILE_55, PROFILE_60, PROFILE_64
from comsol_mcp_core.file_transactions import compute_file_hash
from comsol_mcp_core.hpc_bundle import (
    prepare_hpc_bundle,
    scan_model_portability,
)
from comsol_mcp_core.safety import measure_json_bytes
from comsol_mcp_core.server_registry import register_core_extensions


def _make_synthetic_mph(
    path: Path,
    *,
    comsol_version: str = "6.4.0.429",
    fileversion: int = 2092,
    used_licenses: tuple[str, ...] = ("COMSOL", "CFD"),
    model_xml: str | None = None,
    smodel_json: dict | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fv_line = f"{fileversion}:COMSOL {comsol_version}"
    mi_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<modelInfo comsolVersion="{comsol_version}">\n'
        f'  <licenseInfo products="{" ".join(used_licenses)}"/>\n'
        "</modelInfo>\n"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("fileversion", fv_line)
        zf.writestr("modelinfo.xml", mi_xml)
        zf.writestr("usedlicenses.txt", "\n".join(used_licenses) + "\n")
        if model_xml is not None:
            zf.writestr("model.xml", model_xml)
        if smodel_json is not None:
            zf.writestr("smodel.json", json.dumps(smodel_json))
    return path


class _FakeMCP:
    def __init__(self) -> None:
        self.tools: dict[str, dict] = {}
        self.resources: dict[str, dict] = {}

    def add_tool(self, fn, *, name: str, description: str) -> None:
        assert description.strip()
        self.tools[name] = {"fn": fn, "description": description}

    def resource(self, uri: str, *, name: str, description: str, mime_type: str, **_kwargs):
        def _reg(fn):
            self.resources[uri] = {"fn": fn, "name": name, "mime_type": mime_type}
            return fn

        return _reg


def test_prepare_hpc_bundle_portable_64_pure_lf_and_billing(tmp_path: Path) -> None:
    mph = _make_synthetic_mph(
        tmp_path / "pulse1_stage7.mph",
        comsol_version="6.4.0.429",
        fileversion=2092,
        model_xml='<model><geom tag="geom1"><block tag="blk1"/></geom></model>',
    )
    src_hash_before = compute_file_hash(mph)
    out_dir = tmp_path / "bundle_out"

    res = prepare_hpc_bundle(
        str(mph),
        str(out_dir),
        partition="amd_9755-a8",
        cores_per_node=64,
        walltime="36:00:00",
        sol_tag="sol3",
        expect_elems=1488130,
        tstart=-9.0,
        tend=-5.5,
        dt=0.025,
        start_stage=8,
        end_stage=41,
        min_free_gb=40,
        run_slim_now=False,
    )

    assert res["status"] == "SUCCESS"
    assert res["portable"] is True
    assert res["lf_only"] is True
    assert res["source_sha256"] == src_hash_before
    assert compute_file_hash(mph) == src_hash_before
    # Same major build difference emits a non-blocking warning
    assert any(
        i["category"] == "version_compatibility" and i["severity"] == "warning"
        for i in res["portability_issues"]
    )
    assert res["slim_plan"]["mode"] == "deferred"
    assert res["slim_plan"]["executed"] is False
    assert (out_dir / "run_slim_seed_local.ps1").is_file()
    assert (out_dir / "run_slim_seed_hpc.sh").is_file()

    # Pure LF check across every generated .sh and kit/*.sh and kit/*.java
    sh_and_java_files = list(out_dir.glob("*.sh")) + list((out_dir / "kit").glob("*"))
    assert len(sh_and_java_files) >= 9
    for fpath in sh_and_java_files:
        raw = fpath.read_bytes()
        assert b"\r" not in raw, f"CR byte found in {fpath}"

    # Per-core billing & HYDRA cleanup verification
    for sbatch_name in ("run_smoke_bscc.sh", "run_2step_smoke_bscc.sh", "run_stage_chain_bscc.sh"):
        text = (out_dir / sbatch_name).read_text(encoding="utf-8")
        assert "#SBATCH -p amd_9755-a8" in text
        assert "#SBATCH -N 1" in text
        assert "#SBATCH --ntasks-per-node=64" in text
        assert '-np "${NP}"' in text
        assert "unset HYDRA_LAUNCHER_EXTRA_ARGS HYDRA_BOOTSTRAP" in text
        assert "I_MPI_HYDRA_BOOTSTRAP" in text

    chain_text = (out_dir / "run_stage_chain_bscc.sh").read_text(encoding="utf-8")
    assert "#SBATCH -t 36:00:00" in chain_text

    # 2-step smoke script contents
    smoke2_text = (out_dir / "run_2step_smoke_bscc.sh").read_text(encoding="utf-8")
    assert 'MODE="check"' in smoke2_text
    assert '"maxsteps=2"' in smoke2_text
    assert '"dropseed=true"' in smoke2_text
    assert '"nextseed=none"' in smoke2_text
    assert "CheckPhysicalContinuity" in smoke2_text
    assert '"expect_elems=${EXPECT_ELEMS}"' in smoke2_text

    # Manifest verification
    manifest_path = Path(res["manifest_path"])
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["lf_only"] is True
    assert manifest["portable"] is True
    assert manifest["slurm"]["per_core_billing"] is True
    assert manifest["slurm"]["cores_per_node"] == 64
    assert manifest["source_model"]["sha256"] == src_hash_before
    assert len(manifest["files"]) >= 10
    for entry in manifest["files"]:
        assert Path(entry["path"]).is_file()
        assert entry["sha256"] == compute_file_hash(entry["path"])

    assert measure_json_bytes(res) <= 50_000


@pytest.mark.parametrize(
    ("model_xml", "expected_categories"),
    [
        (
            '<model><func tag="int1" filename="C:\\Users\\alice\\data\\inflow.txt"/></model>',
            {"windows_path", "external_dependency"},
        ),
        (
            '<model><func tag="int1" filename="C:/Users/test/inflow.dat"/></model>',
            {"windows_path"},
        ),
        (
            '<model><geom tag="geom1"><import tag="imp0" filename="E:/work/geom.x_t"/></geom></model>',
            {"windows_path", "external_dependency"},
        ),
        (
            '<model><func tag="int1" filename="/mnt/d/work/profile.csv"/></model>',
            {"windows_path", "external_dependency"},
        ),
        (
            '<model><geom tag="geom1"><import tag="imp1" filename="cad/cylinder_part.x_t"/></geom></model>',
            {"external_dependency"},
        ),
        (
            '<model><geom tag="geom1"><import tag="imp2" filename="assets/housing.step"/></geom></model>',
            {"external_dependency"},
        ),
        (
            '<model><geom tag="geom1"><import tag="imp3" filename="assets/mesh.stl"/></geom></model>',
            {"external_dependency"},
        ),
        (
            '<model><geom tag="geom1"><import tag="imp4" filename="assets/part.igs"/></geom></model>',
            {"external_dependency"},
        ),
    ],
)
def test_portability_scan_detects_paths_and_external_deps(
    tmp_path: Path, model_xml: str, expected_categories: set[str]
) -> None:
    mph = _make_synthetic_mph(tmp_path / "dirty.mph", model_xml=model_xml)
    res = prepare_hpc_bundle(str(mph), str(tmp_path / "out"))

    assert res["status"] == "SUCCESS"
    assert res["portable"] is False
    categories = {
        issue["category"]
        for issue in res["portability_issues"]
        if issue["severity"] == "error"
    }
    assert expected_categories <= categories
    for issue in res["portability_issues"]:
        assert {"severity", "category", "node_path", "detail", "remediation"} <= issue.keys()


def test_portability_scan_detects_windows_only_livelink_license(tmp_path: Path) -> None:
    mph = _make_synthetic_mph(
        tmp_path / "livelink.mph",
        used_licenses=("COMSOL", "LLSOLIDWORKS"),
    )
    res = prepare_hpc_bundle(str(mph), str(tmp_path / "out"))
    assert res["status"] == "SUCCESS"
    assert res["portable"] is False
    assert any(
        i["category"] == "license_module" and i["severity"] == "error"
        for i in res["portability_issues"]
    )


def test_portability_scan_uses_mock_bridge_inspect_model(tmp_path: Path) -> None:
    dummy_mph = tmp_path / "bridge_only.mph"
    dummy_mph.write_bytes(b"non-zip-synthetic-mph")

    fake_bridge = types.SimpleNamespace(
        inspect_model=lambda _p: {
            "comsol_version": "6.4.0.429",
            "licensed_products": ["COMSOL", "CFD"],
            "components": [
                {
                    "tag": "comp1",
                    "geometries": [{"tag": "geom1", "filename": r"E:\models\foil.x_t"}],
                }
            ],
        }
    )

    mcp = _FakeMCP()
    server_mod = types.ModuleType("fake_server")
    tools = register_core_extensions(
        mcp,
        server_mod,
        PROFILE_64,
        lambda: fake_bridge,
        modules=("comsol_mcp_core.hpc_bundle",),
    )
    res = tools["tools"]["prepare_hpc_bundle"](
        str(dummy_mph),
        str(tmp_path / "out"),
    )
    assert res["status"] == "SUCCESS"
    assert res["portable"] is False
    cats = {i["category"] for i in res["portability_issues"] if i["severity"] == "error"}
    assert {"windows_path", "external_dependency"} <= cats


@pytest.mark.parametrize(
    ("src_ver", "src_fv", "tgt_ver"),
    [
        ("5.5.0.359", 1406, "6.4.0.293"),
        ("6.0.0.318", 1651, "6.4.0.293"),
        ("6.4.0.429", 2092, "6.0.0.318"),
    ],
)
def test_portability_fails_closed_on_major_version_mismatch(
    tmp_path: Path, src_ver: str, src_fv: int, tgt_ver: str
) -> None:
    mph = _make_synthetic_mph(
        tmp_path / "mismatch.mph",
        comsol_version=src_ver,
        fileversion=src_fv,
    )
    out_dir = tmp_path / "bundle"
    res = prepare_hpc_bundle(
        str(mph),
        str(out_dir),
        target_comsol_version=tgt_ver,
    )
    assert res["status"] == "ERROR"
    assert res["error_code"] == "MODEL_VALIDATION_FAILED"
    assert res["portable"] is False
    assert any(
        i["category"] == "version_compatibility" and i["severity"] == "error"
        for i in res["portability_issues"]
    )
    assert not (out_dir / "hpc_bundle_manifest.json").exists()


def test_java7_guard_blocks_run_slim_now_on_comsol_55(tmp_path: Path) -> None:
    mph = _make_synthetic_mph(
        tmp_path / "m55.mph",
        comsol_version="5.5.0.359",
        fileversion=1406,
    )
    mcp = _FakeMCP()
    server_mod = types.ModuleType("fake_server_55")
    reg = register_core_extensions(
        mcp,
        server_mod,
        PROFILE_55,
        lambda: None,
        modules=("comsol_mcp_core.hpc_bundle",),
    )
    tool_fn = reg["tools"]["prepare_hpc_bundle"]
    res = tool_fn(
        str(mph),
        str(tmp_path / "out_55"),
        target_comsol_version="5.5.0.359",
        slim_seed=True,
        run_slim_now=True,
    )
    assert res["status"] == "ERROR"
    assert res["error_code"] == "API_UNSUPPORTED"
    assert "Java 7" in res["message"] or "Files.writeString" in res["message"]


@pytest.mark.parametrize(
    ("active_profile", "model_ver", "model_fv", "target_ver"),
    [
        (PROFILE_64, "6.0.0.318", 1651, "6.0.0.318"),
        (PROFILE_60, "6.4.0.429", 2092, "6.4.0.293"),
    ],
)
def test_run_slim_now_rejects_profile_target_major_mismatch(
    tmp_path: Path,
    active_profile,
    model_ver: str,
    model_fv: int,
    target_ver: str,
) -> None:
    mph = _make_synthetic_mph(
        tmp_path / "cross_ver.mph",
        comsol_version=model_ver,
        fileversion=model_fv,
    )
    mcp = _FakeMCP()
    server_mod = types.ModuleType(f"fake_srv_mismatch_{active_profile.version}")
    reg = register_core_extensions(
        mcp,
        server_mod,
        active_profile,
        lambda: None,
        modules=("comsol_mcp_core.hpc_bundle",),
    )
    tool_fn = reg["tools"]["prepare_hpc_bundle"]
    res = tool_fn(
        str(mph),
        str(tmp_path / "out_mismatch"),
        target_comsol_version=target_ver,
        slim_seed=True,
        run_slim_now=True,
    )
    assert res["status"] == "ERROR"
    assert res["error_code"] == "MODEL_VALIDATION_FAILED"
    assert "same_major_only" in res["message"]


def test_run_slim_now_executes_cow_slimming_on_64(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import comsol_mcp_core.hpc_bundle as hb

    mph = _make_synthetic_mph(
        tmp_path / "stage07.mph",
        comsol_version="6.4.0.429",
        fileversion=2092,
    )
    src_hash = compute_file_hash(mph)
    out_dir = tmp_path / "bundle_slim"

    fake_root = tmp_path / "comsol64"
    (fake_root / "bin" / ("win64" if sys.platform == "win32" else "glnxa64")).mkdir(parents=True)
    batch_exe = fake_root / "bin" / ("win64" if sys.platform == "win32" else "glnxa64") / (
        "comsolbatch.exe" if sys.platform == "win32" else "comsolbatch"
    )
    batch_exe.write_bytes(b"stub")

    monkeypatch.setattr(hb, "find_comsol_root_for_profile", lambda _p: fake_root)

    def _fake_compile(_root, _sources, work_dir: Path, _profile, **_kwargs):
        (work_dir / "ExportSlimSeed.class").write_bytes(b"cafe")

    def _fake_run(cmd, **_kwargs):
        out_arg = next(a.split("=", 1)[1] for a in cmd if a.startswith("out="))
        _make_synthetic_mph(Path(out_arg), comsol_version="6.4.0.429", fileversion=2092)
        payload = {
            "status": "SUCCESS",
            "orig_frames": 141,
            "t_last": -9.0,
            "max_abs_diff_after": 0.0,
            "u_fingerprint": {"len": 12000, "l2": 42.5},
        }
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=f"<<<SLIM_JSON>>>{json.dumps(payload)}<<<END_SLIM_JSON>>>\n",
            stderr="",
        )

    monkeypatch.setattr(hb, "compile_java_sources", _fake_compile)
    monkeypatch.setattr(hb.subprocess, "run", _fake_run)

    res = prepare_hpc_bundle(
        str(mph),
        str(out_dir),
        slim_seed=True,
        run_slim_now=True,
    )

    assert res["status"] == "SUCCESS"
    assert res["slim_plan"]["mode"] == "executed"
    assert res["slim_plan"]["executed"] is True
    assert res["slim_plan"]["u_fingerprint"]["len"] == 12000
    assert Path(res["seed_path"]).is_file()
    assert compute_file_hash(mph) == src_hash


@pytest.mark.parametrize("cores", [0, -1, 257, True])
def test_invalid_cores_per_node_rejected(tmp_path: Path, cores) -> None:
    mph = _make_synthetic_mph(tmp_path / "m.mph")
    res = prepare_hpc_bundle(str(mph), str(tmp_path / "out"), cores_per_node=cores)
    assert res["status"] == "ERROR"
    assert res["error_code"] == "INVALID_PARAMETER"


def test_missing_model_rejected(tmp_path: Path) -> None:
    res = prepare_hpc_bundle(str(tmp_path / "missing.mph"), str(tmp_path / "out"))
    assert res["status"] == "ERROR"
    assert res["error_code"] == "MODEL_NOT_FOUND"


@pytest.mark.parametrize("profile", [PROFILE_55, PROFILE_60, PROFILE_64])
def test_server_registry_discovers_prepare_hpc_bundle(profile, tmp_path: Path) -> None:
    mcp = _FakeMCP()
    server_mod = types.ModuleType(f"fake_srv_{profile.version}")
    reg = register_core_extensions(
        mcp,
        server_mod,
        profile,
        lambda: None,
        modules=("comsol_mcp_core.hpc_bundle",),
    )
    assert "prepare_hpc_bundle" in reg["tools"]
    assert "prepare_hpc_bundle" in mcp.tools
    assert getattr(server_mod, "prepare_hpc_bundle") is reg["tools"]["prepare_hpc_bundle"]

    ver_map = {"5.5": ("5.5.0.359", 1406), "6.0": ("6.0.0.318", 1651), "6.4": ("6.4.0.429", 2092)}
    ver_str, fv = ver_map[profile.version]
    mph = _make_synthetic_mph(tmp_path / "ok.mph", comsol_version=ver_str, fileversion=fv)
    out = reg["tools"]["prepare_hpc_bundle"](
        str(mph),
        str(tmp_path / f"bundle_{profile.version}"),
        target_comsol_version=ver_str,
    )
    assert out["status"] == "SUCCESS"
    assert out["comsol_version"] == profile.version
    assert out["portable"] is True


def test_slim_seed_disabled_omits_slim_scripts(tmp_path: Path) -> None:
    mph = _make_synthetic_mph(tmp_path / "noslim.mph")
    out_dir = tmp_path / "bundle_noslim"
    res = prepare_hpc_bundle(str(mph), str(out_dir), slim_seed=False)
    assert res["status"] == "SUCCESS"
    assert res["slim_plan"]["mode"] == "disabled"
    assert res["slim_plan"]["executed"] is False
    assert not (out_dir / "run_slim_seed_local.ps1").exists()
    assert not (out_dir / "run_slim_seed_hpc.sh").exists()
    smoke2 = (out_dir / "run_2step_smoke_bscc.sh").read_text(encoding="utf-8")
    assert "noslim.mph" in smoke2


def test_run_slim_now_rejects_empty_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import comsol_mcp_core.hpc_bundle as hb

    mph = _make_synthetic_mph(tmp_path / "stage07.mph")
    fake_root = tmp_path / "comsol64"
    (fake_root / "bin" / ("win64" if sys.platform == "win32" else "glnxa64")).mkdir(parents=True)
    batch_exe = fake_root / "bin" / ("win64" if sys.platform == "win32" else "glnxa64") / (
        "comsolbatch.exe" if sys.platform == "win32" else "comsolbatch"
    )
    batch_exe.write_bytes(b"stub")

    monkeypatch.setattr(hb, "find_comsol_root_for_profile", lambda _p: fake_root)
    monkeypatch.setattr(
        hb,
        "compile_java_sources",
        lambda _r, _s, work_dir, _p, **_k: (work_dir / "ExportSlimSeed.class").write_bytes(b"cafe"),
    )

    def _empty_fp_run(cmd, **_kwargs):
        out_arg = next(a.split("=", 1)[1] for a in cmd if a.startswith("out="))
        _make_synthetic_mph(Path(out_arg))
        payload = {"status": "SUCCESS", "u_fingerprint": {"len": 0}}
        return subprocess.CompletedProcess(
            cmd, 0, stdout=f"<<<SLIM_JSON>>>{json.dumps(payload)}<<<END_SLIM_JSON>>>\n", stderr=""
        )

    monkeypatch.setattr(hb.subprocess, "run", _empty_fp_run)

    res = prepare_hpc_bundle(str(mph), str(tmp_path / "out_bad_fp"), slim_seed=True, run_slim_now=True)
    assert res["status"] == "ERROR"
    assert res["error_code"] == "MODEL_VALIDATION_FAILED"


def test_portability_scan_detects_smodel_json_paths(tmp_path: Path) -> None:
    mph = _make_synthetic_mph(
        tmp_path / "smodel_win.mph",
        smodel_json={
            "apiClass": "Model",
            "displayLabel": "C:\\ignore_label_only.mph",
            "nodes": [
                {
                    "tag": "int1",
                    "modelEntityPath": "/func/int1",
                    "settings": [{"name": "filename", "value": "D:\\data\\vel_inlet.csv"}],
                }
            ],
        },
    )
    res = prepare_hpc_bundle(str(mph), str(tmp_path / "out_smodel"))
    assert res["status"] == "SUCCESS"
    assert res["portable"] is False
    assert any(
        i["category"] == "windows_path" and "D:\\data\\vel_inlet.csv" in i["detail"]
        for i in res["portability_issues"]
    )
    assert any(
        i["category"] == "external_dependency" and "vel_inlet.csv" in i["detail"]
        for i in res["portability_issues"]
    )


def test_real_repo_mph_portability_scan_if_present() -> None:
    sample = Path(__file__).resolve().parents[1] / "reports" / "hydro_mcp_channel_20261221.mph"
    if not sample.is_file():
        pytest.skip("Optional local sample .mph not present")
    report = scan_model_portability(sample, target_comsol_version="6.4.0.293")
    assert report["version_compatibility"]["compatible"] is True
    assert report["version_compatibility"]["fileversion"] == 2092
    assert report["portable"] is True
