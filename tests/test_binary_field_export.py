"""Unit and integration tests for binary flow-field tensor export (Milestone 3 / R3)."""

from __future__ import annotations

import base64
import inspect
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from comsol_mcp_core import binary_export, server_registry
from comsol_mcp_core.compatibility import PROFILE_55, PROFILE_60, PROFILE_64
from comsol_mcp_core.errors import (
    ComsolError,
    InvalidParameterError,
    ModelNotFoundError,
    ModelValidationError,
)
from hydro_disturb_bench import memmap_cache
from hydro_disturb_bench.memmap_cache import bf16_u16_to_float32 as ref_bf16_to_fp32
from hydro_disturb_bench.memmap_cache import float32_to_bf16_u16 as ref_fp32_to_bf16
from hydro_disturb_bench.world_model_dataloader import WorldModelMemmapDataset


def _decode_json_arg(arg: str) -> dict:
    if arg.startswith("base64:"):
        raw = base64.b64decode(arg[7:]).decode("utf-8")
        return json.loads(raw)
    return json.loads(arg)


def _make_mock_mph(
    path: Path,
    *,
    fileversion: int | None = None,
    version_str: str = "6.4.0.429",
) -> Path:
    if fileversion is None:
        path.write_bytes(b"MOCK_MPH_DATA")
    else:
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("fileversion", f"{fileversion}:COMSOL {version_str}\n")
    return path


class _MockMcpServer:
    def __init__(self) -> None:
        self.tools: dict[str, object] = {}
        self.resources: dict[str, object] = {}

    def add_tool(self, fn, *, name: str, description: str) -> None:
        assert name not in self.tools
        assert description.strip()
        self.tools[name] = fn

    def resource(self, uri: str, *, name: str, description: str, mime_type: str):
        assert name and description and mime_type

        def _decorator(fn):
            self.resources[uri] = fn
            return fn

        return _decorator


def test_c04_default_grid_and_solid_cylinder() -> None:
    grid = binary_export.c04_default_grid(0.30)
    gx = binary_export.resolve_axis_coordinates(grid["x"], "x")
    gy = binary_export.resolve_axis_coordinates(grid["y"], "y")
    gz = binary_export.resolve_axis_coordinates(grid["z"], "z")

    assert gx.shape == (192,)
    assert gy.shape == (64,)
    assert gz.shape == (96,)
    assert np.isclose(gx[0], -0.60 + 0.5 * 0.01875)
    assert np.isclose(gy[0], -2.10 + 0.5 * 0.01875)
    assert np.isclose(gz[0], -0.90 + 0.5 * 0.01875)

    cyl = binary_export.c04_default_solid_cylinder(0.30)
    assert cyl == {"x": 0.0, "z_cross": 0.0, "radius": 0.15, "mask_inside": True}


def test_npy_v1_header_and_axis_layouts_and_masking(tmp_path: Path) -> None:
    model_path = _make_mock_mph(tmp_path / "dummy.mph")
    out_npy = tmp_path / "c04_field.npy"
    meta_json = tmp_path / "c04_field.meta.json"

    u0 = 1.5
    diameter = 0.30
    rho = 1025.8944
    p_inf = 101325.0

    # Small 3D grid preserving C04 axis mapping: x(8), y_span(4), z_cross(6)
    small_grid = {
        "x": {"min": -0.30, "max": 0.50, "count": 8, "cell_centered": True},
        "y": {"min": -0.20, "max": 0.20, "count": 4, "cell_centered": True},
        "z": {"min": -0.30, "max": 0.30, "count": 6, "cell_centered": True},
    }
    cyl = {"x": 0.0, "z_cross": 0.0, "radius": 0.15, "mask_inside": True}

    gx = binary_export.resolve_axis_coordinates(small_grid["x"], "x")
    gz = binary_export.resolve_axis_coordinates(small_grid["z"], "z")
    X = gx.reshape((1, 1, 8))
    Z = gz.reshape((1, 6, 1))
    inside = np.sqrt(X**2 + Z**2) <= 0.15
    assert inside.any() and (~inside).any()

    captured: dict = {}

    class _FakeBridge:
        def _run_bridge(self, args, root=None, **kwargs):
            del root, kwargs
            captured["args"] = args
            spec = _decode_json_arg(args[3])
            captured["spec"] = spec
            staging_npy = Path(args[2])

            # Synthesize raw physical (T=2, C=4, ny=4, nz=6, nx=8) with NaNs inside cylinder
            arr = np.empty((2, 4, 4, 6, 8), dtype=np.float32)
            arr[:, 0] = 2.0 * u0
            arr[:, 1] = -0.5 * u0
            arr[:, 2] = 0.25 * u0
            arr[:, 3] = p_inf + 0.5 * rho * (u0**2)
            # Inject NaNs inside solid cylinder to verify masking removes them
            for ti in range(2):
                for ci in range(4):
                    arr[ti, ci][np.broadcast_to(inside, (4, 6, 8))] = np.nan
            np.save(staging_npy, arr)

            if "meta_json_path" in spec:
                Path(spec["meta_json_path"]).write_text(
                    json.dumps({"status": "SUCCESS", "times": [10.0, 10.2]}),
                    encoding="utf-8",
                )
            return {
                "status": "SUCCESS",
                "operation": "export_field_binary",
                "dataset_tag": "dset1",
                "solution_tag": "sol1",
                "sdim": 3,
                "axis_order": spec["axis_order"],
                "expressions": ["u", "w", "v", "p"],
                "units": ["m/s", "m/s", "m/s", "Pa"],
                "solnums": [1, 2],
                "times": [10.0, 10.2],
                "output_npy": str(staging_npy),
                "shape": [2, 4, 4, 6, 8],
                "dtype": "float32",
                "bytes_written": staging_npy.stat().st_size,
                "non_finite_count": 0,
            }

    res = binary_export.export_field_binary(
        model_path,
        out_npy,
        grid=small_grid,
        solid_cylinder=cyl,
        meta_json_path=meta_json,
        nondimensionalize=True,
        u0=u0,
        diameter=diameter,
        rho=rho,
        p_inf=p_inf,
        bridge_factory=_FakeBridge,
    )

    assert res["status"] == "SUCCESS"
    assert res["nondimensionalized"] is True
    assert res["non_finite_count"] == 0
    assert res["output_npy"] == str(out_npy.resolve())
    assert res["meta_json_path"] == str(meta_json.resolve())
    assert out_npy.is_file() and meta_json.is_file()
    assert not (tmp_path / ".staging").exists() or not any((tmp_path / ".staging").rglob("*.npy"))

    hdr = binary_export.read_npy_header(out_npy)
    assert hdr["shape"] == (2, 4, 4, 6, 8)
    assert hdr["dtype"] == "float32"
    assert hdr["fortran_order"] is False

    loaded = np.load(out_npy)
    assert np.isfinite(loaded).all()
    solid_3d = np.broadcast_to(inside, (4, 6, 8))
    fluid_3d = ~solid_3d
    assert np.all(loaded[:, :, solid_3d] == 0.0)
    assert np.allclose(loaded[:, 0, fluid_3d], 2.0)
    assert np.allclose(loaded[:, 1, fluid_3d], -0.5)
    assert np.allclose(loaded[:, 2, fluid_3d], 0.25)
    assert np.allclose(loaded[:, 3, fluid_3d], 0.5, atol=1e-5)

    meta_disk = json.loads(meta_json.read_text(encoding="utf-8"))
    assert meta_disk["nondimensionalized"] is True
    assert meta_disk["output_npy"] == str(out_npy.resolve())
    assert meta_disk["sha256"] == res["output_sha256"]


def test_c_x_y_z_and_squeeze_t_and_2d_and_hdf5_memmap_parity(tmp_path: Path) -> None:
    # 1. C_X_Y_Z -> HDF5 v2.0 + BFloat16 Memmap parity
    small_grid = {
        "x": {"min": -0.30, "max": 0.50, "count": 8, "cell_centered": True},
        "y": {"min": -0.20, "max": 0.20, "count": 4, "cell_centered": True},
        "z": {"min": -0.30, "max": 0.30, "count": 6, "cell_centered": True},
    }
    cyl = {"x": 0.0, "z_cross": 0.0, "radius": 0.15, "mask_inside": True}
    raw_c_x_y_z = tmp_path / "field_xyz.npy"

    # Build deterministic physical field in C_X_Y_Z order: (T=2, C=4, nx=8, nz=6, ny=4)
    gx = binary_export.resolve_axis_coordinates(small_grid["x"], "x")
    gy = binary_export.resolve_axis_coordinates(small_grid["y"], "y")
    gz = binary_export.resolve_axis_coordinates(small_grid["z"], "z")
    X = gx.reshape((8, 1, 1))
    Z = gz.reshape((1, 6, 1))
    Y = gy.reshape((1, 1, 4))

    arr_xyz = np.zeros((2, 4, 8, 6, 4), dtype=np.float32)
    for ti in range(2):
        arr_xyz[ti, 0] = (ti + 1) * (X + 0.1 * Z + 0.01 * Y) * 2.0  # u -> u_star*2
        arr_xyz[ti, 1] = 2.0 * (Z - 0.5 * X)  # w
        arr_xyz[ti, 2] = 2.0 * (Y + 0.2)  # v
        arr_xyz[ti, 3] = 4.0 * 1000.0 * (X * 0.3)  # p
    np.save(raw_c_x_y_z, arr_xyz)

    h5_path = tmp_path / "re100k_sample.h5"
    h5_res = binary_export.to_hdf5_v2(
        raw_c_x_y_z,
        h5_path,
        reynolds_number=100000.0,
        u0=2.0,
        diameter=0.30,
        rho=1000.0,
        times=[5.0, 5.1],
        step_indices=[10, 11],
        grid=small_grid,
        solid_cylinder=cyl,
        axis_order="C_X_Y_Z",
        compression="gzip",
        compression_opts=4,
    )
    assert h5_res["shape"] == [2, 6, 4, 6, 8]
    with h5py.File(h5_path, "r") as f:
        assert f["flow_fields"].shape == (2, 6, 4, 6, 8)
        assert f["flow_fields"].chunks == (1, 6, 4, 6, 8)
        assert f["flow_fields"].compression == "gzip"
        assert list(f.attrs["tensor_channels"]) == list(binary_export.HDF5_CHANNEL_NAMES)
        assert np.allclose(f["time_physical_s"][:], [5.0, 5.1])
        assert np.allclose(f["time_nondim_ctu"][:], [5.0 * 2.0 / 0.3, 5.1 * 2.0 / 0.3])
        assert list(f["step_indices"][:]) == [10, 11]
        assert set(f["coordinates"].keys()) == {
            "x_stream_m",
            "y_cross_m",
            "z_span_m",
            "x_star",
            "y_star",
            "z_star",
        }
        # Compare HDF5 values against C_Z_Y_X transposition
        h5_u_star = f["flow_fields"][:, 0]
        expected_u_star = np.transpose(arr_xyz[:, 0] / 2.0, (0, 3, 2, 1))
        solid = f["flow_fields"][0, 5] > 0.5
        assert np.all(h5_u_star[:, solid] == 0.0)
        assert np.allclose(h5_u_star[:, ~solid], expected_u_star[:, ~solid], atol=1e-6)

        # Verify Memmap cache conversion and BFloat16 bit-exact parity with memmap_cache.py
        mm_dir = tmp_path / "memmap_out"
        mm_res = binary_export.to_memmap_cache(
            raw_c_x_y_z,
            mm_dir,
            dtype_mode="bf16",
            case_name="re100k",
            reynolds_number=100000.0,
            u0=2.0,
            diameter=0.30,
            rho=1000.0,
            times=[5.0, 5.1],
            step_indices=[10, 11],
            grid=small_grid,
            solid_cylinder=cyl,
            axis_order="C_X_Y_Z",
        )
        assert mm_res["shape"] == [2, 4, 4, 6, 8]
        index = json.loads(Path(mm_res["index_path"]).read_text(encoding="utf-8"))
        assert index["format_version"] == "WorldModel-Memmap-v1.0"
        assert index["total_frames"] == 2
        geom = np.load(mm_res["geometry_path"])
        assert np.allclose(geom, f["flow_fields"][0, 4:6])

        mm_u16 = np.memmap(mm_res["dat_path"], dtype=np.uint16, mode="r", shape=(2, 4, 4, 6, 8))
        ref_u16 = ref_fp32_to_bf16(f["flow_fields"][:, 0:4])
        assert np.array_equal(np.asarray(mm_u16), ref_u16)
        restored = binary_export.bf16_u16_to_float32(mm_u16)
        assert np.array_equal(restored, ref_bf16_to_fp32(ref_u16))

        # Real downstream loader & benchmark interop
        ds = WorldModelMemmapDataset(
            mm_dir,
            context_len=1,
            pred_len=1,
            regime="full",
            return_torch=False,
        )
        sample = ds[0]
        assert sample["x_ctx"].shape == (1, 4, 4, 6, 8)
        assert sample["y_fut"].shape == (1, 4, 4, 6, 8)
        bench = memmap_cache.benchmark_memmap_read(mm_dir, num_reads=4)
        assert bench["num_reads"] == 4

    # 1b. Default reynolds_number=None also interoperates with WorldModelMemmapDataset
    mm_default_re = tmp_path / "memmap_default_re"
    binary_export.to_memmap_cache(
        raw_c_x_y_z,
        mm_default_re,
        dtype_mode="bf16",
        case_name="default_re",
        u0=2.0,
        diameter=0.30,
        rho=1000.0,
        grid=small_grid,
        solid_cylinder=cyl,
        axis_order="C_X_Y_Z",
    )
    ds_default_re = WorldModelMemmapDataset(
        mm_default_re, context_len=1, pred_len=1, regime="full", return_torch=False
    )
    assert ds_default_re[0]["cond"].shape == (3,)

    # 2. 2D arbitrary expressions + float64 check
    arr_2d = tmp_path / "field_2d.npy"
    raw_2d = np.ones((1, 2, 5, 7), dtype=np.float64) * 3.0
    np.save(arr_2d, raw_2d)
    nd_2d = binary_export.nondimensionalize_npy(
        arr_2d,
        u0=2.0,
        expressions=["V", "es.Ex"],
        axis_order="C_Y_X",
    )
    assert nd_2d["units"] == ["1", "raw"]
    out_2d = np.load(arr_2d)
    assert out_2d.dtype == np.float64
    assert np.allclose(out_2d[0, 0], 1.5)
    assert np.allclose(out_2d[0, 1], 3.0)


def test_bf16_nan_canonicalization_and_c_x_y_z_mask_and_squeeze_t(tmp_path: Path) -> None:
    # 1. NaN edge bit-patterns must match memmap_cache.float32_to_bf16_u16
    raw_u32 = np.array(
        [
            0x00000000,
            0x80000000,
            0x7F7FFFFF,
            0x7F800000,
            0xFF800000,
            0x7FC00000,
            0x7F800001,
            0x7FFFFFFF,
            0xFFFFFFFF,
            0xFFC00000,
        ],
        dtype=np.uint32,
    )
    arr = raw_u32.view(np.float32)
    assert np.array_equal(
        binary_export.float32_to_bf16_u16(arr),
        ref_fp32_to_bf16(arr),
    )

    # 2. C_X_Y_Z (192, 96, 64) nondimensionalize_npy must apply default C04 cylinder mask when grid=None
    c04_xyz = tmp_path / "c04_xyz.npy"
    np.save(c04_xyz, np.ones((1, 4, 192, 96, 64), dtype=np.float32) * 2.0)
    nd_xyz = binary_export.nondimensionalize_npy(
        c04_xyz,
        u0=2.0,
        diameter=0.30,
        solid_cylinder=binary_export.c04_default_solid_cylinder(0.30),
        grid=None,
        axis_order="C_X_Y_Z",
    )
    assert nd_xyz["non_finite_count"] == 0
    loaded_xyz = np.load(c04_xyz)
    assert float(loaded_xyz.min()) == 0.0
    assert float(loaded_xyz.max()) == 1.0

    # 3. squeeze_t=True drops leading T=1 axis end-to-end
    mph = _make_mock_mph(tmp_path / "squeeze.mph")
    squeezed_npy = tmp_path / "squeezed.npy"

    class _SqueezeBridge:
        def _run_bridge(self, args, root=None, **kwargs):
            del root, kwargs
            spec = _decode_json_arg(args[3])
            assert spec["squeeze_t"] is True
            staging_npy = Path(args[2])
            np.save(staging_npy, np.full((4, 4, 6, 8), 2.0, dtype=np.float32))
            return {
                "status": "SUCCESS",
                "operation": "export_field_binary",
                "shape": [4, 4, 6, 8],
                "dtype": "float32",
                "times": [0.5],
                "solnums": [1],
                "expressions": ["u", "w", "v", "p"],
            }

    small_grid = {
        "x": {"min": -0.30, "max": 0.50, "count": 8, "cell_centered": True},
        "y": {"min": -0.20, "max": 0.20, "count": 4, "cell_centered": True},
        "z": {"min": -0.30, "max": 0.30, "count": 6, "cell_centered": True},
    }
    res_sq = binary_export.export_field_binary(
        mph,
        squeezed_npy,
        grid=small_grid,
        squeeze_t=True,
        solid_cylinder={"x": 0.0, "z_cross": 0.0, "radius": 0.15, "mask_inside": True},
        nondimensionalize=True,
        u0=2.0,
        bridge_factory=_SqueezeBridge,
    )
    assert res_sq["shape"] == [4, 4, 6, 8]
    sq_arr = np.load(squeezed_npy)
    assert sq_arr.shape == (4, 4, 6, 8)
    assert float(sq_arr.min()) == 0.0


def test_cow_safety_and_cross_version_and_tamper_guards(tmp_path: Path) -> None:
    model_path = _make_mock_mph(tmp_path / "baseline.mph", fileversion=2092)  # COMSOL 6.4
    out_npy = tmp_path / "existing.npy"
    out_npy.write_bytes(b"existing")

    # 1. Missing model
    with pytest.raises(ModelNotFoundError):
        binary_export.export_field_binary(tmp_path / "missing.mph", tmp_path / "x.npy")

    # 2. Cross-major mismatch (6.4 model on 5.5 profile)
    with pytest.raises(ModelValidationError):
        binary_export.export_field_binary(
            model_path,
            tmp_path / "x.npy",
            profile=PROFILE_55,
            bridge_factory=lambda: None,
        )

    # 3. allow_overwrite=False rejects pre-existing output
    with pytest.raises(ComsolError):
        binary_export.export_field_binary(
            model_path,
            out_npy,
            allow_overwrite=False,
            bridge_factory=lambda: None,
        )

    # 4. Invalid suffix / axis_order / dtype / nondim without u0
    with pytest.raises(InvalidParameterError):
        binary_export.export_field_binary(
            model_path,
            tmp_path / "bad.txt",
            bridge_factory=lambda: None,
        )
    with pytest.raises(InvalidParameterError):
        binary_export.export_field_binary(
            model_path,
            tmp_path / "ok.npy",
            axis_order="INVALID",
            bridge_factory=lambda: None,
        )
    with pytest.raises(InvalidParameterError):
        binary_export.export_field_binary(
            model_path,
            tmp_path / "ok.npy",
            nondimensionalize=True,
            u0=None,
            bridge_factory=lambda: None,
        )

    # 5. Source tampering detection + quarantine
    class _TamperingBridge:
        def _run_bridge(self, args, root=None, **kwargs):
            del root, kwargs
            np.save(Path(args[2]), np.zeros((1, 4, 2, 2, 2), dtype=np.float32))
            Path(args[1]).write_bytes(b"TAMPERED")
            return {"status": "SUCCESS"}

    tamper_model = _make_mock_mph(tmp_path / "tamper.mph")
    tamper_out = tmp_path / "tamper_out.npy"
    with pytest.raises(ModelValidationError, match="Safety violation"):
        binary_export.export_field_binary(
            tamper_model,
            tamper_out,
            bridge_factory=_TamperingBridge,
        )
    assert not tamper_out.exists()


@pytest.mark.parametrize("profile", [PROFILE_55, PROFILE_60, PROFILE_64])
def test_server_registry_discovery_and_mcp_tool_guard(tmp_path: Path, profile) -> None:
    mcp = _MockMcpServer()
    server_mod = SimpleNamespace()

    class _FakeBridge:
        def _run_bridge(self, args, root=None, **kwargs):
            del root, kwargs
            staging_npy = Path(args[2])
            np.save(staging_npy, np.ones((1, 4, 64, 96, 192), dtype=np.float32))
            return {
                "status": "SUCCESS",
                "operation": "export_field_binary",
                "shape": [1, 4, 64, 96, 192],
                "dtype": "float32",
                "times": [0.0],
                "solnums": [1],
                "expressions": ["u", "w", "v", "p"],
            }

    registered = server_registry.register_core_extensions(
        mcp, server_mod, profile, lambda: _FakeBridge()
    )
    assert "export_field_binary" in registered["tools"]
    assert "export_field_binary" in mcp.tools
    assert hasattr(server_mod, "export_field_binary")

    tool_fn = mcp.tools["export_field_binary"]
    sig = inspect.signature(tool_fn)
    for param in sig.parameters.values():
        assert param.kind not in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        )

    mph = _make_mock_mph(tmp_path / "m.mph")
    out_npy = tmp_path / "out_c04.npy"
    res = tool_fn(model_path=str(mph), output_npy_path=str(out_npy))
    assert res["status"] == "SUCCESS"
    assert res["shape"] == [1, 4, 64, 96, 192]
    assert len(json.dumps(res).encode("utf-8")) < 10_000
    assert out_npy.is_file()


@pytest.mark.integration
def test_live_comsol64_export_field_binary_smoke(tmp_path: Path) -> None:
    """Smoke test real ComsolBridge64 export-field-binary against a local solved .mph if present."""
    from hydro_disturb_bench.comsol_java import bridge

    try:
        root = bridge.find_comsol_root()
    except Exception as exc:
        pytest.skip(f"COMSOL 6.4 not installed locally: {exc}")

    # Look for a local solved baseline .mph (read-only CoW)
    candidates = [
        Path(r"E:\comsol_models"),
        Path("models"),
        Path("."),
    ]
    mph_path = None
    for base in candidates:
        if base.is_dir():
            for found in sorted(base.glob("*.mph")):
                try:
                    info = bridge.inspect_model(found, root=root)
                    if any(s.get("n_steps", 0) > 0 for s in info.get("solutions", [])):
                        mph_path = found
                        break
                except Exception:
                    continue
        if mph_path is not None:
            break

    if mph_path is None:
        pytest.skip("No local solved 6.4 .mph with time steps found for live smoke test")

    out_npy = tmp_path / "live_smoke.npy"
    res = binary_export.export_field_binary(
        mph_path,
        out_npy,
        solnums=[1],
        grid={
            "x": {"min": -0.2, "max": 0.2, "count": 4, "cell_centered": True},
            "y": {"min": -0.2, "max": 0.2, "count": 4, "cell_centered": True},
            "z": {"min": -0.2, "max": 0.2, "count": 4, "cell_centered": True},
        },
        axis_order="C_Z_Y_X",
        bridge_factory=lambda: bridge,
        profile=PROFILE_64,
        root=root,
        timeout_sec=180.0,
    )
    assert res["status"] == "SUCCESS"
    hdr = binary_export.read_npy_header(out_npy)
    assert hdr["shape"] == (1, 4, 4, 4, 4)
    assert hdr["dtype"] == "float32"
