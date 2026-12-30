"""Binary flow-field tensor export, nondimensionalization, and ML cache conversion."""

from __future__ import annotations

import datetime
import json
import os
import tempfile
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from .compatibility import ComsolVersionProfile, check_model_version_compat
from .errors import (
    ComsolConnectionError,
    ComsolError,
    InvalidParameterError,
    ModelNotFoundError,
    ModelValidationError,
    map_error,
)
from .file_transactions import (
    compute_file_hash,
    publish_staging_file,
    quarantine_staging_file,
    task_staging_session,
)
from .java_bridge_base import (
    bridge_call_options,
    encode_json_arg,
    paths_alias,
    to_safe_path,
    validate_output_target,
)
from .safety import ERR_COW_VIOLATION, run_guarded, validate_cow_paths

C04_DEFAULT_EXPRESSIONS: tuple[str, ...] = ("u", "w", "v", "p")
DEFAULT_2D_EXPRESSIONS: tuple[str, ...] = ("u", "v", "p")
C04_SPATIAL_SHAPE: tuple[int, int, int] = (64, 96, 192)
C04_SPATIAL_SHAPE_XYZ: tuple[int, int, int] = (192, 96, 64)
C04_STATIC_SHAPE: tuple[int, int, int, int] = (2, 64, 96, 192)
C04_CHANNEL_NAMES: tuple[str, ...] = ("u_star", "v_cross_star", "w_span_star", "p_star")
HDF5_CHANNEL_NAMES: tuple[str, ...] = (
    "u_star",
    "v_cross_star",
    "w_span_star",
    "p_star",
    "sdf_star",
    "solid_mask",
)
VALID_AXIS_ORDERS: tuple[str, ...] = ("C_Z_Y_X", "C_X_Y_Z", "C_Y_X", "C_X_Y")

_VELOCITY_EXPRESSIONS = frozenset(
    {
        "u",
        "v",
        "w",
        "u_stream",
        "v_cross",
        "w_span",
        "spf.u",
        "spf.u_mag",
        "u_star",
        "v_cross_star",
        "w_span_star",
    }
)
_PRESSURE_EXPRESSIONS = frozenset({"p", "p_raw", "p_star", "spf.p"})


def c04_default_grid(diameter: float = 0.30) -> dict[str, dict[str, Any]]:
    """Return canonical C04 192x96x64 cell-centered ROI grid coordinates in meters."""
    diam = float(diameter)
    if diam <= 0.0:
        raise InvalidParameterError(f"diameter must be positive, got {diameter}")
    delta = diam / 16.0
    return {
        "x": {"min": -2.0 * diam, "step": delta, "count": 192, "cell_centered": True},
        "y": {"min": -7.0 * diam, "step": delta, "count": 64, "cell_centered": True},
        "z": {"min": -3.0 * diam, "step": delta, "count": 96, "cell_centered": True},
    }


def c04_default_solid_cylinder(
    diameter: float = 0.30,
    *,
    mask_inside: bool = True,
) -> dict[str, Any]:
    """Return canonical C04 cylinder cross-section specification at (x=0, z_cross=0)."""
    diam = float(diameter)
    if diam <= 0.0:
        raise InvalidParameterError(f"diameter must be positive, got {diameter}")
    return {
        "x": 0.0,
        "z_cross": 0.0,
        "radius": diam / 2.0,
        "mask_inside": bool(mask_inside),
    }


def resolve_axis_coordinates(axis_spec: Any, axis_name: str) -> np.ndarray:
    """Resolve an axis specification dict or list into a 1D float64 coordinate array."""
    if isinstance(axis_spec, (list, tuple, np.ndarray)):
        arr = np.asarray(axis_spec, dtype=np.float64)
        if arr.ndim != 1 or arr.size == 0:
            raise InvalidParameterError(f"Grid axis '{axis_name}' must be a non-empty 1D sequence")
        return arr

    if not isinstance(axis_spec, dict):
        raise InvalidParameterError(f"Grid axis '{axis_name}' must be a list or dict")

    if "values" in axis_spec and axis_spec["values"] is not None:
        arr = np.asarray(axis_spec["values"], dtype=np.float64)
        if arr.ndim != 1 or arr.size == 0:
            raise InvalidParameterError(f"Grid axis '{axis_name}.values' must be non-empty 1D")
        return arr

    if "min" not in axis_spec or "count" not in axis_spec:
        raise InvalidParameterError(
            f"Grid axis '{axis_name}' requires 'values', or 'min' and 'count'"
        )
    count = int(axis_spec["count"])
    if count <= 0:
        raise InvalidParameterError(f"Grid axis '{axis_name}' count must be > 0, got {count}")

    amin = float(axis_spec["min"])
    cell_centered = bool(axis_spec.get("cell_centered", False))
    if "step" in axis_spec and axis_spec["step"] is not None:
        step = float(axis_spec["step"])
    elif "max" in axis_spec and axis_spec["max"] is not None:
        amax = float(axis_spec["max"])
        if cell_centered:
            step = (amax - amin) / count
        else:
            step = 0.0 if count == 1 else (amax - amin) / (count - 1)
    else:
        raise InvalidParameterError(f"Grid axis '{axis_name}' requires either 'step' or 'max'")

    idx = np.arange(count, dtype=np.float64)
    offset = 0.5 if cell_centered else 0.0
    return amin + (idx + offset) * step


def read_npy_header(npy_path: Path | str) -> dict[str, Any]:
    """Read shape, dtype, and Fortran order from a NumPy .npy file without loading data."""
    path = Path(npy_path)
    if not path.is_file():
        raise ModelNotFoundError(f".npy file does not exist: {path}")
    with path.open("rb") as f:
        magic = f.read(6)
        if magic != b"\x93NUMPY":
            raise ModelValidationError(f"Invalid NumPy .npy magic header in {path}")
        major = int.from_bytes(f.read(1), "little")
        minor = int.from_bytes(f.read(1), "little")
        if major == 1:
            shape, fortran_order, dtype = np.lib.format.read_array_header_1_0(
                _seek_reset(f)
            )
        elif major == 2:
            shape, fortran_order, dtype = np.lib.format.read_array_header_2_0(
                _seek_reset(f)
            )
        else:
            raise ModelValidationError(f"Unsupported .npy version {major}.{minor} in {path}")
        data_offset = f.tell()
    return {
        "version": f"{major}.{minor}",
        "shape": tuple(int(dim) for dim in shape),
        "dtype": str(dtype),
        "fortran_order": bool(fortran_order),
        "header_bytes": int(data_offset),
        "file_bytes": int(path.stat().st_size),
    }


def _seek_reset(fh: Any) -> Any:
    fh.seek(0)
    magic_ver = fh.read(8)
    if len(magic_ver) != 8:
        raise ModelValidationError("Truncated .npy file header")
    return fh


def float32_to_bf16_u16(arr: np.ndarray) -> np.ndarray:
    """Convert float32 array to IEEE-754 BFloat16 stored in uint16 (RNE rounding)."""
    f32 = np.ascontiguousarray(arr, dtype=np.float32)
    u32 = f32.view(np.uint32)
    nan_mask = (u32 & np.uint32(0x7FFFFFFF)) > np.uint32(0x7F800000)
    lsb = (u32 >> np.uint32(16)) & np.uint32(1)
    rounded = u32 + np.uint32(0x7FFF) + lsb
    bf16 = (rounded >> np.uint32(16)).astype(np.uint16)
    if np.any(nan_mask):
        bf16[nan_mask] = np.uint16(0x7FC0)
    return bf16


def bf16_u16_to_float32(arr_u16: np.ndarray) -> np.ndarray:
    """Restore uint16-encoded BFloat16 array back to float32."""
    u32 = np.ascontiguousarray(arr_u16, dtype=np.uint16).astype(np.uint32) << np.uint32(16)
    return u32.view(np.float32)


def _normalize_axis_order(axis_order: str) -> str:
    norm = str(axis_order).strip().upper()
    if norm not in VALID_AXIS_ORDERS:
        raise InvalidParameterError(
            f"Unsupported axis_order '{axis_order}'. Expected one of {VALID_AXIS_ORDERS}"
        )
    return norm


def _normalize_dtype(dtype: str) -> str:
    norm = str(dtype).strip().lower()
    if norm in ("float32", "f4", "<f4"):
        return "float32"
    if norm in ("float64", "f8", "<f8"):
        return "float64"
    raise InvalidParameterError(
        f"Unsupported dtype '{dtype}'. Expected 'float32' or 'float64'"
    )


def _validate_solnums(solnums: Any) -> str | list[int]:
    if isinstance(solnums, str):
        norm = solnums.strip().lower()
        if norm in ("auto", "all"):
            return norm
        raise InvalidParameterError(
            f"Invalid solnums string '{solnums}'. Expected 'auto', 'all', or list of ints"
        )
    if isinstance(solnums, (list, tuple)):
        if not solnums:
            raise InvalidParameterError("solnums list cannot be empty")
        out: list[int] = []
        for idx in solnums:
            if isinstance(idx, bool) or not isinstance(idx, (int, np.integer)) or int(idx) <= 0:
                raise InvalidParameterError(
                    f"solnums entries must be positive 1-based integers, got {idx!r}"
                )
            out.append(int(idx))
        return out
    raise InvalidParameterError("solnums must be 'auto', 'all', or a list of positive integers")


def _validate_expressions(expressions: Sequence[str] | None) -> list[str] | None:
    if expressions is None:
        return None
    if isinstance(expressions, (str, bytes)) or not isinstance(expressions, Sequence):
        raise InvalidParameterError("expressions must be a sequence of non-empty expression strings")
    out: list[str] = []
    for expr in expressions:
        if not isinstance(expr, str) or not expr.strip():
            raise InvalidParameterError(f"Invalid expression entry: {expr!r}")
        out.append(expr.strip())
    if not out:
        raise InvalidParameterError("expressions cannot be empty")
    return out


def _check_cow_or_raise(
    source_path: Path | None,
    output_path: Path,
    *,
    allow_overwrite: bool,
) -> None:
    if output_path.is_symlink():
        raise ComsolError(
            ERR_COW_VIOLATION,
            f"Output path cannot be a symlink: {output_path}",
        )
    cow_err = validate_cow_paths(source_path, output_path, allow_overwrite=allow_overwrite)
    if cow_err is not None:
        raise ComsolError(
            str(cow_err.get("error_code", ERR_COW_VIOLATION)),
            str(cow_err.get("message", "Copy-on-write safety violation")),
            details=str(cow_err.get("details", "")),
        )
    if source_path is not None and paths_alias(source_path, output_path):
        raise ComsolError(
            ERR_COW_VIOLATION,
            "Source and output path cannot resolve to the same file or hardlink",
        )


def _compute_solid_mask_from_grid(
    grid: dict[str, Any],
    solid_cylinder: dict[str, Any],
    *,
    axis_order: str,
    spatial_shape: tuple[int, ...],
) -> tuple[np.ndarray, np.ndarray, dict[str, np.ndarray]]:
    """Compute (solid_mask_bool, sdf_m, axes_1d) matching axis_order and spatial_shape."""
    gx = resolve_axis_coordinates(grid["x"], "x").astype(np.float32)
    gy = resolve_axis_coordinates(grid["y"], "y").astype(np.float32)
    cyl_x = float(solid_cylinder.get("x", 0.0))
    cyl_z = float(solid_cylinder.get("z_cross", solid_cylinder.get("y", 0.0)))
    radius = float(solid_cylinder.get("radius", 0.15))

    if len(spatial_shape) == 3:
        if "z" not in grid:
            raise InvalidParameterError("3D grid requires 'z' axis coordinates")
        gz = resolve_axis_coordinates(grid["z"], "z").astype(np.float32)
        if axis_order in ("C_X_Y_Z", "C_X_Y"):
            expected = (gx.size, gz.size, gy.size)
            if spatial_shape != expected:
                raise ModelValidationError(
                    f"Spatial shape {spatial_shape} does not match C_X_Y_Z grid {expected}"
                )
            dx = (gx - cyl_x).reshape((gx.size, 1, 1))
            dz = (gz - cyl_z).reshape((1, gz.size, 1))
            radial = np.sqrt(dx * dx + dz * dz).astype(np.float32)
            radial = np.broadcast_to(radial, expected)
        else:
            expected = (gy.size, gz.size, gx.size)
            if spatial_shape != expected:
                raise ModelValidationError(
                    f"Spatial shape {spatial_shape} does not match C_Z_Y_X grid {expected}"
                )
            dx = (gx - cyl_x).reshape((1, 1, gx.size))
            dz = (gz - cyl_z).reshape((1, gz.size, 1))
            radial = np.sqrt(dx * dx + dz * dz).astype(np.float32)
            radial = np.broadcast_to(radial, expected)
        axes = {"x": gx, "y_span": gy, "z_cross": gz}
    elif len(spatial_shape) == 2:
        if axis_order in ("C_X_Y_Z", "C_X_Y"):
            expected = (gx.size, gy.size)
            if spatial_shape != expected:
                raise ModelValidationError(
                    f"2D spatial shape {spatial_shape} does not match C_X_Y grid {expected}"
                )
            dx = (gx - cyl_x).reshape((gx.size, 1))
            dy = (gy - cyl_z).reshape((1, gy.size))
        else:
            expected = (gy.size, gx.size)
            if spatial_shape != expected:
                raise ModelValidationError(
                    f"2D spatial shape {spatial_shape} does not match C_Y_X grid {expected}"
                )
            dx = (gx - cyl_x).reshape((1, gx.size))
            dy = (gy - cyl_z).reshape((gy.size, 1))
        radial = np.broadcast_to(np.sqrt(dx * dx + dy * dy).astype(np.float32), expected)
        axes = {"x": gx, "y": gy}
    else:
        raise ModelValidationError(f"Unsupported spatial dimensionality: {spatial_shape}")

    sdf_m = (radial - np.float32(radius)).astype(np.float32)
    solid_mask = radial <= np.float32(radius)
    return solid_mask, sdf_m, axes


def _scale_expression_channel(
    expr: str,
    values: np.ndarray,
    *,
    u0: float,
    rho: float,
    p_inf: float,
) -> tuple[np.ndarray, str]:
    key = expr.strip().lower()
    if key in _VELOCITY_EXPRESSIONS:
        return (values / u0), "1"
    if key in _PRESSURE_EXPRESSIONS:
        return ((values - p_inf) / (rho * (u0**2))), "1"
    return values, "raw"


def nondimensionalize_npy(
    npy_path: Path | str,
    *,
    u0: float,
    diameter: float = 0.30,
    rho: float = 1025.8944,
    p_inf: float = 0.0,
    expressions: Sequence[str] = C04_DEFAULT_EXPRESSIONS,
    solid_cylinder: dict[str, Any] | None = None,
    grid: dict[str, Any] | None = None,
    axis_order: str = "C_Z_Y_X",
    output_npy_path: Path | str | None = None,
    allow_overwrite: bool = True,
) -> dict[str, Any]:
    """Nondimensionalize a binary flow-field .npy tensor in streaming fashion."""
    u0_f = float(u0)
    diam_f = float(diameter)
    rho_f = float(rho)
    p_inf_f = float(p_inf)
    if u0_f <= 0.0 or diam_f <= 0.0 or rho_f <= 0.0:
        raise InvalidParameterError("u0, diameter, and rho must be strictly positive")

    src_npy = Path(npy_path)
    if not src_npy.is_file():
        raise ModelNotFoundError(f"Input .npy file does not exist: {src_npy}")
    dst_npy = src_npy if output_npy_path is None else Path(output_npy_path)
    in_place = output_npy_path is None or paths_alias(src_npy, dst_npy)
    if not in_place:
        validate_output_target(dst_npy, ".npy")
        _check_cow_or_raise(src_npy, dst_npy, allow_overwrite=allow_overwrite)

    norm_axis = _normalize_axis_order(axis_order)
    expr_list = _validate_expressions(expressions) or list(C04_DEFAULT_EXPRESSIONS)

    arr = np.load(str(src_npy), mmap_mode="r")
    spatial_ndim = 3 if norm_axis in ("C_Z_Y_X", "C_X_Y_Z") else 2
    has_t_axis = arr.ndim == spatial_ndim + 2
    if not has_t_axis and arr.ndim != spatial_ndim + 1:
        raise ModelValidationError(
            f"Unexpected tensor ndim={arr.ndim} for axis_order={norm_axis}; shape={arr.shape}"
        )

    n_steps = arr.shape[0] if has_t_axis else 1
    n_channels = arr.shape[1] if has_t_axis else arr.shape[0]
    spatial_shape = tuple(int(d) for d in (arr.shape[2:] if has_t_axis else arr.shape[1:]))
    if len(expr_list) != n_channels:
        raise InvalidParameterError(
            f"expressions length ({len(expr_list)}) must match channel count ({n_channels})"
        )

    solid_mask: np.ndarray | None = None
    if solid_cylinder is not None and bool(solid_cylinder.get("mask_inside", True)):
        eff_grid = grid
        if eff_grid is None and (
            (norm_axis == "C_Z_Y_X" and spatial_shape == C04_SPATIAL_SHAPE)
            or (norm_axis == "C_X_Y_Z" and spatial_shape == C04_SPATIAL_SHAPE_XYZ)
        ):
            eff_grid = c04_default_grid(diam_f)
        if eff_grid is not None:
            solid_mask, _, _ = _compute_solid_mask_from_grid(
                eff_grid, solid_cylinder, axis_order=norm_axis, spatial_shape=spatial_shape
            )

    dst_npy.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(dst_npy.parent), prefix=f".tmp_{dst_npy.stem}_", suffix=".npy")
    os.close(fd)
    tmp_path = Path(tmp_name)
    non_finite_count = 0
    units: list[str] = []
    try:
        out_mm = np.lib.format.open_memmap(
            str(tmp_path), mode="w+", dtype=arr.dtype, shape=arr.shape
        )
        try:
            for ti in range(n_steps):
                frame = np.array(arr[ti] if has_t_axis else arr, copy=True)
                for ci, expr in enumerate(expr_list):
                    scaled, unit = _scale_expression_channel(
                        expr, frame[ci], u0=u0_f, rho=rho_f, p_inf=p_inf_f
                    )
                    if ti == 0:
                        units.append(unit)
                    if solid_mask is not None:
                        scaled = np.where(solid_mask, np.asarray(0.0, dtype=arr.dtype), scaled)
                    non_finite_count += int(np.count_nonzero(~np.isfinite(scaled)))
                    frame[ci] = scaled.astype(arr.dtype, copy=False)
                if has_t_axis:
                    out_mm[ti] = frame
                else:
                    out_mm[:] = frame
            out_mm.flush()
        finally:
            del out_mm
        del arr
        os.replace(str(tmp_path), str(dst_npy))
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return {
        "output_npy": str(dst_npy.resolve()),
        "shape": [int(d) for d in read_npy_header(dst_npy)["shape"]],
        "dtype": str(read_npy_header(dst_npy)["dtype"]),
        "units": units,
        "non_finite_count": non_finite_count,
        "sha256": compute_file_hash(dst_npy),
        "nondimensionalized": True,
        "u0": u0_f,
        "diameter": diam_f,
        "rho": rho_f,
        "p_inf": p_inf_f,
    }


def _canonicalize_3d_spatial(
    frame_4d: np.ndarray,
    *,
    axis_order: str,
) -> np.ndarray:
    """Ensure (C, Nz_span, Ny_cross, Nx_stream) ordering regardless of C_Z_Y_X vs C_X_Y_Z."""
    if axis_order == "C_Z_Y_X":
        return frame_4d
    if axis_order == "C_X_Y_Z":
        # (C, Nx, Nz_cross, Ny_span) -> (C, Ny_span, Nz_cross, Nx)
        return np.transpose(frame_4d, (0, 3, 2, 1))
    raise InvalidParameterError(f"3D HDF5/Memmap requires 3D axis_order, got '{axis_order}'")


def _resolve_static_geometry(
    *,
    spatial_shape: tuple[int, int, int],
    diameter: float,
    grid: dict[str, Any] | None,
    solid_cylinder: dict[str, Any] | None,
) -> tuple[np.ndarray, np.ndarray, dict[str, np.ndarray]]:
    eff_grid = grid
    if eff_grid is None:
        if spatial_shape == C04_SPATIAL_SHAPE:
            eff_grid = c04_default_grid(diameter)
        else:
            raise InvalidParameterError(
                f"grid is required for non-C04 spatial shape {spatial_shape}"
            )
    eff_cyl = solid_cylinder if solid_cylinder is not None else c04_default_solid_cylinder(diameter)
    solid_bool, sdf_m, axes = _compute_solid_mask_from_grid(
        eff_grid, eff_cyl, axis_order="C_Z_Y_X", spatial_shape=spatial_shape
    )
    sdf_star = (sdf_m / np.float32(diameter)).astype(np.float32)
    solid_f32 = solid_bool.astype(np.float32)
    return sdf_star, solid_f32, axes


def to_hdf5_v2(
    npy_path: Path | str,
    output_hdf5_path: Path | str,
    *,
    reynolds_number: float,
    u0: float,
    diameter: float = 0.30,
    rho: float = 1025.8944,
    p_inf: float = 0.0,
    times: Sequence[float] | None = None,
    step_indices: Sequence[int] | None = None,
    grid: dict[str, Any] | None = None,
    expressions: Sequence[str] = C04_DEFAULT_EXPRESSIONS,
    solid_cylinder: dict[str, Any] | None = None,
    already_nondimensionalized: bool = False,
    axis_order: str = "C_Z_Y_X",
    model_path: Path | str = "",
    compression: str = "gzip",
    compression_opts: int = 4,
    allow_overwrite: bool = False,
) -> dict[str, Any]:
    """Convert a 4-channel binary .npy flow field into WorldModel 6-channel HDF5 v2.0."""
    try:
        import h5py  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError("h5py is required to export HDF5 v2.0 datasets") from exc

    u0_f = float(u0)
    diam_f = float(diameter)
    rho_f = float(rho)
    p_inf_f = float(p_inf)
    re_f = float(reynolds_number)
    if u0_f <= 0.0 or diam_f <= 0.0 or rho_f <= 0.0 or re_f <= 0.0:
        raise InvalidParameterError("reynolds_number, u0, diameter, and rho must be positive")

    src_npy = Path(npy_path)
    if not src_npy.is_file():
        raise ModelNotFoundError(f"Input .npy file does not exist: {src_npy}")
    out_h5 = Path(output_hdf5_path)
    if out_h5.suffix.lower() not in (".h5", ".hdf5"):
        raise InvalidParameterError(f"Output HDF5 must end with .h5 or .hdf5, got {out_h5}")
    _check_cow_or_raise(src_npy, out_h5, allow_overwrite=allow_overwrite)

    norm_axis = _normalize_axis_order(axis_order)
    if norm_axis not in ("C_Z_Y_X", "C_X_Y_Z"):
        raise InvalidParameterError(f"to_hdf5_v2 requires 3D axis_order, got '{axis_order}'")

    expr_list = _validate_expressions(expressions) or list(C04_DEFAULT_EXPRESSIONS)
    arr = np.load(str(src_npy), mmap_mode="r")
    if arr.ndim == 4:
        has_t = False
        n_steps = 1
        n_ch = arr.shape[0]
        raw_spatial = tuple(int(d) for d in arr.shape[1:])
    elif arr.ndim == 5:
        has_t = True
        n_steps = arr.shape[0]
        n_ch = arr.shape[1]
        raw_spatial = tuple(int(d) for d in arr.shape[2:])
    else:
        raise ModelValidationError(f"Expected 4D or 5D 3D flow tensor, got shape {arr.shape}")

    if n_ch != 4 or len(expr_list) != 4:
        raise InvalidParameterError(
            f"HDF5 v2.0 requires 4 dynamic channels (got shape={arr.shape}, exprs={expr_list})"
        )

    canonical_spatial = (
        raw_spatial
        if norm_axis == "C_Z_Y_X"
        else (raw_spatial[2], raw_spatial[1], raw_spatial[0])
    )
    sdf_star, solid_f32, axes = _resolve_static_geometry(
        spatial_shape=canonical_spatial,
        diameter=diam_f,
        grid=grid,
        solid_cylinder=solid_cylinder,
    )
    solid_bool = solid_f32 > 0.5

    t_phys = (
        np.arange(n_steps, dtype=np.float32)
        if times is None
        else np.asarray(times, dtype=np.float32)
    )
    if t_phys.shape != (n_steps,):
        raise InvalidParameterError(f"times length {t_phys.shape} does not match T={n_steps}")
    t_star = (t_phys * (u0_f / diam_f)).astype(np.float32)
    step_arr = (
        np.arange(1, n_steps + 1, dtype=np.int32)
        if step_indices is None
        else np.asarray(step_indices, dtype=np.int32)
    )
    if step_arr.shape != (n_steps,):
        raise InvalidParameterError(
            f"step_indices length {step_arr.shape} does not match T={n_steps}"
        )

    out_h5.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = out_h5.parent / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    stage_id = uuid.uuid4().hex[:12]

    nz, ny, nx = canonical_spatial
    with tempfile.TemporaryDirectory(dir=staging_dir, prefix=stage_id) as work:
        staging_h5 = Path(work) / out_h5.name
        with task_staging_session(staging_h5, stage_id):
            with h5py.File(str(staging_h5), "w") as h5f:
                flow_dset = h5f.create_dataset(
                    "flow_fields",
                    shape=(n_steps, 6, nz, ny, nx),
                    dtype=np.float32,
                    chunks=(1, 6, nz, ny, nx),
                    compression=compression,
                    compression_opts=compression_opts if compression == "gzip" else None,
                )
                h5f.create_dataset("time_physical_s", data=t_phys)
                h5f.create_dataset("time_nondim_ctu", data=t_star)
                h5f.create_dataset("step_indices", data=step_arr)

                coords = h5f.create_group("coordinates")
                x_1d = axes["x"]
                z_cross_1d = axes["z_cross"]
                y_span_1d = axes["y_span"]
                coords.create_dataset("x_stream_m", data=x_1d)
                coords.create_dataset("y_cross_m", data=z_cross_1d)
                coords.create_dataset("z_span_m", data=y_span_1d)
                coords.create_dataset("x_star", data=(x_1d / diam_f).astype(np.float32))
                coords.create_dataset("y_star", data=(z_cross_1d / diam_f).astype(np.float32))
                coords.create_dataset(
                    "z_star",
                    data=((y_span_1d - y_span_1d.min()) / diam_f).astype(np.float32),
                )

                h5f.attrs["dataset_title"] = "3D CFD Cylinder Flow World Model Benchmark"
                h5f.attrs["reynolds_number"] = re_f
                h5f.attrs["u0_m_s"] = u0_f
                h5f.attrs["cylinder_diameter_m"] = diam_f
                h5f.attrs["density_kg_m3"] = rho_f
                h5f.attrs["kinematic_viscosity_m2_s"] = float(u0_f * diam_f / re_f)
                h5f.attrs["tensor_channels"] = list(HDF5_CHANNEL_NAMES)
                h5f.attrs["tensor_shape"] = [n_steps, 6, nz, ny, nx]
                h5f.attrs["channel_units"] = ["1", "1", "1", "1", "1", "binary"]
                h5f.attrs["created_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                h5f.attrs["source_model"] = str(model_path or src_npy)

                for ti in range(n_steps):
                    raw_frame = np.asarray(arr[ti] if has_t else arr, dtype=np.float32)
                    frame_4ch = _canonicalize_3d_spatial(raw_frame, axis_order=norm_axis).copy()
                    for ci, expr in enumerate(expr_list):
                        ch = frame_4ch[ci]
                        if not already_nondimensionalized:
                            ch, _ = _scale_expression_channel(
                                expr, ch, u0=u0_f, rho=rho_f, p_inf=p_inf_f
                            )
                        ch = np.where(solid_bool, np.float32(0.0), ch)
                        if not np.isfinite(ch).all():
                            raise ModelValidationError(
                                f"Frame {ti} channel '{expr}' contains non-finite values"
                            )
                        frame_4ch[ci] = ch
                    frame_6ch = np.empty((6, nz, ny, nx), dtype=np.float32)
                    frame_6ch[0:4] = frame_4ch
                    frame_6ch[4] = sdf_star
                    frame_6ch[5] = solid_f32
                    flow_dset[ti] = frame_6ch
            del arr

            try:
                publish_staging_file(
                    staging_path=staging_h5,
                    output_path=out_h5,
                    stage_id=stage_id,
                    allow_overwrite=allow_overwrite,
                )
            except Exception:
                quarantine_staging_file(staging_h5, out_h5, stage_id, reason="failed")
                raise

    return {
        "status": "SUCCESS",
        "output_hdf5": str(out_h5.resolve()),
        "shape": [n_steps, 6, nz, ny, nx],
        "tensor_channels": list(HDF5_CHANNEL_NAMES),
        "reynolds_number": re_f,
        "u0": u0_f,
        "diameter": diam_f,
        "rho": rho_f,
        "bytes_written": int(out_h5.stat().st_size),
        "sha256": compute_file_hash(out_h5),
    }


def to_memmap_cache(
    npy_path: Path | str,
    output_dir: Path | str,
    *,
    dtype_mode: str = "bf16",
    case_name: str | None = None,
    reynolds_number: float | None = None,
    u0: float = 1.0,
    diameter: float = 0.30,
    rho: float = 1025.8944,
    p_inf: float = 0.0,
    times: Sequence[float] | None = None,
    step_indices: Sequence[int] | None = None,
    grid: dict[str, Any] | None = None,
    expressions: Sequence[str] = C04_DEFAULT_EXPRESSIONS,
    solid_cylinder: dict[str, Any] | None = None,
    already_nondimensionalized: bool = False,
    axis_order: str = "C_Z_Y_X",
    allow_overwrite: bool = False,
) -> dict[str, Any]:
    """Convert a 4-channel binary .npy flow field into a WorldModel-Memmap-v1.0 directory."""
    if dtype_mode not in ("bf16", "fp32"):
        raise InvalidParameterError(f"Unsupported dtype_mode '{dtype_mode}'; expected 'bf16' or 'fp32'")

    u0_f = float(u0)
    diam_f = float(diameter)
    rho_f = float(rho)
    p_inf_f = float(p_inf)
    if u0_f <= 0.0 or diam_f <= 0.0 or rho_f <= 0.0:
        raise InvalidParameterError("u0, diameter, and rho must be positive")

    src_npy = Path(npy_path)
    if not src_npy.is_file():
        raise ModelNotFoundError(f"Input .npy file does not exist: {src_npy}")
    out_dir = Path(output_dir)
    if out_dir.is_symlink():
        raise ComsolError(ERR_COW_VIOLATION, f"Output directory cannot be a symlink: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)

    norm_axis = _normalize_axis_order(axis_order)
    if norm_axis not in ("C_Z_Y_X", "C_X_Y_Z"):
        raise InvalidParameterError(f"to_memmap_cache requires 3D axis_order, got '{axis_order}'")

    expr_list = _validate_expressions(expressions) or list(C04_DEFAULT_EXPRESSIONS)
    arr = np.load(str(src_npy), mmap_mode="r")
    if arr.ndim == 4:
        has_t = False
        n_steps = 1
        n_ch = arr.shape[0]
        raw_spatial = tuple(int(d) for d in arr.shape[1:])
    elif arr.ndim == 5:
        has_t = True
        n_steps = arr.shape[0]
        n_ch = arr.shape[1]
        raw_spatial = tuple(int(d) for d in arr.shape[2:])
    else:
        raise ModelValidationError(f"Expected 4D or 5D 3D flow tensor, got shape {arr.shape}")

    if n_ch != 4 or len(expr_list) != 4:
        raise InvalidParameterError(
            f"Memmap cache requires 4 dynamic channels (got shape={arr.shape}, exprs={expr_list})"
        )

    canonical_spatial = (
        raw_spatial
        if norm_axis == "C_Z_Y_X"
        else (raw_spatial[2], raw_spatial[1], raw_spatial[0])
    )
    sdf_star, solid_f32, axes = _resolve_static_geometry(
        spatial_shape=canonical_spatial,
        diameter=diam_f,
        grid=grid,
        solid_cylinder=solid_cylinder,
    )
    solid_bool = solid_f32 > 0.5
    geom_static = np.stack([sdf_star, solid_f32], axis=0).astype(np.float32)

    x_1d = axes["x"]
    z_cross_1d = axes["z_cross"]
    y_span_1d = axes["y_span"]
    coords_payload = {
        "x_stream_m": np.ascontiguousarray(x_1d, dtype=np.float32),
        "y_cross_m": np.ascontiguousarray(z_cross_1d, dtype=np.float32),
        "z_span_m": np.ascontiguousarray(y_span_1d, dtype=np.float32),
        "x_star": np.ascontiguousarray(x_1d / diam_f, dtype=np.float32),
        "y_star": np.ascontiguousarray(z_cross_1d / diam_f, dtype=np.float32),
        "z_star": np.ascontiguousarray((y_span_1d - y_span_1d.min()) / diam_f, dtype=np.float32),
    }

    t_phys = (
        np.arange(n_steps, dtype=np.float32)
        if times is None
        else np.asarray(times, dtype=np.float32)
    )
    if t_phys.shape != (n_steps,):
        raise InvalidParameterError(f"times length {t_phys.shape} does not match T={n_steps}")
    t_ctu = (t_phys * (u0_f / diam_f)).astype(np.float32)
    step_arr = (
        np.arange(1, n_steps + 1, dtype=np.int32)
        if step_indices is None
        else np.asarray(step_indices, dtype=np.int32)
    )

    stem = (case_name or src_npy.stem).strip() or "case"
    geom_path = out_dir / "geometry_static.npy"
    coords_path = out_dir / "coordinates.npz"
    dat_path = out_dir / f"{stem}_dyn4ch_{dtype_mode}.dat"
    aux_path = out_dir / f"{stem}_aux.npz"
    index_path = out_dir / "memmap_index.json"

    for p in (dat_path, aux_path):
        if p.exists() and not allow_overwrite:
            raise ComsolError(
                ERR_COW_VIOLATION,
                f"Output file exists and allow_overwrite=False: {p}",
            )

    np_dtype = np.uint16 if dtype_mode == "bf16" else np.float32
    nz, ny, nx = canonical_spatial
    tmp_dat = out_dir / f".tmp_{dat_path.name}"
    if tmp_dat.exists():
        tmp_dat.unlink()

    mmap_out = np.memmap(str(tmp_dat), dtype=np_dtype, mode="w+", shape=(n_steps, 4, nz, ny, nx))
    try:
        for ti in range(n_steps):
            raw_frame = np.asarray(arr[ti] if has_t else arr, dtype=np.float32)
            frame_4ch = _canonicalize_3d_spatial(raw_frame, axis_order=norm_axis).copy()
            for ci, expr in enumerate(expr_list):
                ch = frame_4ch[ci]
                if not already_nondimensionalized:
                    ch, _ = _scale_expression_channel(expr, ch, u0=u0_f, rho=rho_f, p_inf=p_inf_f)
                ch = np.where(solid_bool, np.float32(0.0), ch)
                if not np.isfinite(ch).all():
                    raise ModelValidationError(
                        f"Frame {ti} channel '{expr}' contains non-finite values"
                    )
                frame_4ch[ci] = ch
            mmap_out[ti] = (
                float32_to_bf16_u16(frame_4ch) if dtype_mode == "bf16" else frame_4ch
            )
        mmap_out.flush()
    finally:
        del mmap_out
        del arr

    os.replace(str(tmp_dat), str(dat_path))
    if not geom_path.exists() or allow_overwrite:
        np.save(str(geom_path), geom_static)
    if not coords_path.exists() or allow_overwrite:
        np.savez(str(coords_path), **coords_payload)
    np.savez(
        str(aux_path),
        flow_time_physical_s=t_phys,
        flow_time_nondim_ctu=t_ctu,
        step_indices=step_arr,
    )

    dx = float(np.mean(np.diff(coords_payload["x_star"]))) if x_1d.size > 1 else 0.0
    dy = float(np.mean(np.diff(coords_payload["y_star"]))) if z_cross_1d.size > 1 else 0.0
    dz = float(np.mean(np.diff(coords_payload["z_star"]))) if y_span_1d.size > 1 else 0.0
    size_gib = dat_path.stat().st_size / (1024**3)
    dt_star_median = float(np.median(np.diff(t_ctu))) if n_steps > 1 else 0.0
    stationary_ctu = [float(t_ctu[0]), float(t_ctu[-1])] if n_steps > 0 else [0.0, 0.0]
    eff_re = float(reynolds_number) if reynolds_number is not None else 0.0
    case_entry = {
        "case": stem,
        "dat_file": dat_path.name,
        "aux_file": aux_path.name,
        "shape": [n_steps, 4, nz, ny, nx],
        "dtype": dtype_mode,
        "storage_dtype": "uint16_bf16" if dtype_mode == "bf16" else "float32",
        "size_gib": round(size_gib, 4),
        "reynolds_number": eff_re,
        "u0_m_s": u0_f,
        "cylinder_diameter_m": diam_f,
        "density_kg_m3": rho_f,
        "stationary_start_idx": 0,
        "stationary_ctu": stationary_ctu,
        "dt_star_median": dt_star_median,
    }
    index_data = {
        "format_version": "WorldModel-Memmap-v1.0",
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "dtype": dtype_mode,
        "dynamic_channels": list(C04_CHANNEL_NAMES),
        "static_channels": ["sdf_star", "solid_mask"],
        "shared_geometry": {
            "geometry_file": geom_path.name,
            "geometry_shape": [2, nz, ny, nx],
            "geometry_dtype": "float32",
            "coordinates_file": coords_path.name,
            "grid_spacing_star": [dz, dy, dx],
        },
        "total_cases": 1,
        "total_frames": n_steps,
        "total_size_gib": round(size_gib, 4),
        "cases": [case_entry],
    }
    index_path.write_text(json.dumps(index_data, indent=2), encoding="utf-8")

    return {
        "status": "SUCCESS",
        "output_dir": str(out_dir.resolve()),
        "index_path": str(index_path.resolve()),
        "dat_path": str(dat_path.resolve()),
        "geometry_path": str(geom_path.resolve()),
        "coordinates_path": str(coords_path.resolve()),
        "aux_path": str(aux_path.resolve()),
        "shape": [n_steps, 4, nz, ny, nx],
        "dtype": dtype_mode,
        "total_frames": n_steps,
    }


def _default_bridge_factory() -> Any:
    try:
        from hydro_disturb_bench.comsol_java import bridge as default_bridge

        return default_bridge
    except ImportError as exc:
        raise ComsolConnectionError(
            "No bridge_factory provided and hydro_disturb_bench.comsol_java.bridge is unavailable"
        ) from exc


def export_field_binary(
    model_path: str | Path,
    output_npy_path: str | Path,
    *,
    dataset_tag: str = "auto",
    expressions: Sequence[str] | None = None,
    solnums: str | list[int] = "auto",
    grid: dict[str, Any] | None = None,
    axis_order: str = "C_Z_Y_X",
    squeeze_t: bool = False,
    dtype: str = "float32",
    solid_cylinder: dict[str, Any] | None = None,
    meta_json_path: str | Path | None = None,
    nondimensionalize: bool = False,
    u0: float | None = None,
    diameter: float = 0.30,
    rho: float = 1025.8944,
    p_inf: float = 0.0,
    reynolds_number: float | None = None,
    allow_overwrite: bool = False,
    output_hdf5_path: str | Path | None = None,
    output_memmap_dir: str | Path | None = None,
    timeout_sec: float | None = None,
    bridge_factory: Callable[[], Any] | None = None,
    profile: ComsolVersionProfile | None = None,
    root: Path | None = None,
    process_runner: Any = None,
) -> dict[str, Any]:
    """Export 2D/3D COMSOL transient field tensors directly to a NumPy .npy binary file.

    Returns compact tensor metadata (never raw field arrays) and enforces read-only CoW checks
    with pre/post SHA-256 verification on ``model_path``.
    """
    src_p = Path(model_path)
    out_p = Path(output_npy_path)
    if src_p.is_symlink():
        raise ModelValidationError(f"Source model path cannot be a symlink: {src_p}")
    if not src_p.is_file():
        raise ModelNotFoundError(f"Source model file does not exist: {src_p}")

    validate_output_target(out_p, ".npy")
    _check_cow_or_raise(src_p, out_p, allow_overwrite=allow_overwrite)

    out_meta: Path | None = None
    if meta_json_path is not None:
        out_meta = Path(meta_json_path)
        validate_output_target(out_meta, ".json")
        _check_cow_or_raise(src_p, out_meta, allow_overwrite=allow_overwrite)

    out_h5: Path | None = None
    if output_hdf5_path is not None:
        out_h5 = Path(output_hdf5_path)
        if out_h5.suffix.lower() not in (".h5", ".hdf5"):
            raise InvalidParameterError(f"Output HDF5 must end with .h5 or .hdf5, got {out_h5}")
        _check_cow_or_raise(src_p, out_h5, allow_overwrite=allow_overwrite)

    if profile is not None:
        check_model_version_compat(src_p, profile.version, raise_on_mismatch=True)

    norm_axis = _normalize_axis_order(axis_order)
    norm_dtype = _normalize_dtype(dtype)
    norm_solnums = _validate_solnums(solnums)
    norm_exprs = _validate_expressions(expressions)
    if not isinstance(dataset_tag, str) or not dataset_tag.strip():
        raise InvalidParameterError("dataset_tag must be a non-empty string")

    if grid is not None:
        if not isinstance(grid, dict) or "x" not in grid or "y" not in grid:
            raise InvalidParameterError("grid must be a dict containing at least 'x' and 'y' axes")
        resolve_axis_coordinates(grid["x"], "x")
        resolve_axis_coordinates(grid["y"], "y")
        if "z" in grid and grid["z"] is not None:
            resolve_axis_coordinates(grid["z"], "z")

    if nondimensionalize:
        if u0 is None or float(u0) <= 0.0:
            raise InvalidParameterError("nondimensionalize=True requires positive u0")
        if float(diameter) <= 0.0 or float(rho) <= 0.0:
            raise InvalidParameterError("diameter and rho must be strictly positive")

    bridge = bridge_factory() if bridge_factory is not None else _default_bridge_factory()
    run_bridge_fn = getattr(bridge, "_run_bridge", None) or getattr(bridge, "run_bridge", None)
    if not callable(run_bridge_fn):
        raise ComsolConnectionError("Active COMSOL bridge does not expose _run_bridge/run_bridge")

    hash_before = compute_file_hash(src_p)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    if out_meta is not None:
        out_meta.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = out_p.parent / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    stage_id = uuid.uuid4().hex[:12]
    opts = bridge_call_options(process_runner, timeout_sec)

    with tempfile.TemporaryDirectory(dir=staging_dir, prefix=stage_id) as work:
        staging_npy = Path(work) / out_p.name
        staging_meta = (Path(work) / out_meta.name) if out_meta is not None else None

        export_spec: dict[str, Any] = {
            "dataset_tag": dataset_tag.strip(),
            "solnums": norm_solnums,
            "axis_order": norm_axis,
            "squeeze_t": bool(squeeze_t),
            "dtype": norm_dtype,
        }
        if norm_exprs is not None:
            export_spec["expressions"] = norm_exprs
        if grid is not None:
            export_spec["grid"] = grid
        if solid_cylinder is not None:
            export_spec["solid_cylinder"] = solid_cylinder
        if staging_meta is not None:
            export_spec["meta_json_path"] = to_safe_path(staging_meta)

        args = [
            "export-field-binary",
            to_safe_path(src_p),
            to_safe_path(staging_npy),
            encode_json_arg(export_spec),
        ]

        with task_staging_session(staging_npy, stage_id):
            try:
                res = run_bridge_fn(args, root=root, **opts)
            except Exception:
                quarantine_staging_file(staging_npy, out_p, stage_id, reason="failed")
                raise

            hash_after = compute_file_hash(src_p)
            if hash_before != hash_after:
                quarantine_staging_file(staging_npy, out_p, stage_id, reason="failed")
                raise ModelValidationError(
                    f"Safety violation: source model modified during export_field_binary! "
                    f"Before: {hash_before}, After: {hash_after}"
                )

            if isinstance(res, dict) and res.get("status") == "ERROR":
                quarantine_staging_file(staging_npy, out_p, stage_id, reason="failed")
                raise map_error(
                    str(res.get("error_code", "SOLVER_FAILED")),
                    str(res.get("message", "export-field-binary failed")),
                    str(res.get("details", "")),
                )

            if not staging_npy.is_file():
                quarantine_staging_file(staging_npy, out_p, stage_id, reason="failed")
                raise ModelValidationError(
                    f"Java bridge completed without producing binary output: {staging_npy}"
                )

            npy_meta = read_npy_header(staging_npy)
            eff_exprs = res.get("expressions") or norm_exprs or list(C04_DEFAULT_EXPRESSIONS)

            if nondimensionalize:
                nd_info = nondimensionalize_npy(
                    staging_npy,
                    u0=float(u0),  # type: ignore[arg-type]
                    diameter=float(diameter),
                    rho=float(rho),
                    p_inf=float(p_inf),
                    expressions=eff_exprs,
                    solid_cylinder=solid_cylinder,
                    grid=grid,
                    axis_order=norm_axis,
                    allow_overwrite=True,
                )
                res["nondimensionalized"] = True
                res["units"] = nd_info["units"]
                res["non_finite_count"] = nd_info["non_finite_count"]
                res["sha256"] = nd_info["sha256"]
                res["nondim_params"] = {
                    "u0": float(u0),  # type: ignore[arg-type]
                    "diameter": float(diameter),
                    "rho": float(rho),
                    "p_inf": float(p_inf),
                }
                if staging_meta is not None and staging_meta.is_file():
                    meta_obj = json.loads(staging_meta.read_text(encoding="utf-8"))
                    meta_obj["nondimensionalized"] = True
                    meta_obj["units"] = nd_info["units"]
                    meta_obj["non_finite_count"] = nd_info["non_finite_count"]
                    meta_obj["sha256"] = nd_info["sha256"]
                    meta_obj["nondim_params"] = res["nondim_params"]
                    meta_obj["output_npy"] = str(out_p.resolve())
                    staging_meta.write_text(json.dumps(meta_obj, indent=2), encoding="utf-8")
            elif staging_meta is not None and staging_meta.is_file():
                meta_obj = json.loads(staging_meta.read_text(encoding="utf-8"))
                meta_obj["output_npy"] = str(out_p.resolve())
                staging_meta.write_text(json.dumps(meta_obj, indent=2), encoding="utf-8")

            try:
                publish_staging_file(
                    staging_path=staging_npy,
                    output_path=out_p,
                    stage_id=stage_id,
                    allow_overwrite=allow_overwrite,
                )
                if staging_meta is not None and out_meta is not None and staging_meta.is_file():
                    publish_staging_file(
                        staging_path=staging_meta,
                        output_path=out_meta,
                        stage_id=f"{stage_id}_meta",
                        allow_overwrite=allow_overwrite,
                    )
            except Exception:
                quarantine_staging_file(staging_npy, out_p, stage_id, reason="failed")
                raise

    res["source_sha256"] = hash_before
    res["output_npy"] = str(out_p.resolve())
    res["output_sha256"] = compute_file_hash(out_p)
    res.setdefault("shape", list(npy_meta["shape"]))
    res.setdefault("dtype", norm_dtype)
    if out_meta is not None:
        res["meta_json_path"] = str(out_meta.resolve())

    if out_h5 is not None:
        eff_re = float(reynolds_number) if reynolds_number is not None else 1.0
        eff_u0 = float(u0) if u0 is not None else 1.0
        res["hdf5_export"] = to_hdf5_v2(
            out_p,
            out_h5,
            reynolds_number=eff_re,
            u0=eff_u0,
            diameter=float(diameter),
            rho=float(rho),
            p_inf=float(p_inf),
            times=res.get("times"),
            step_indices=res.get("solnums"),
            grid=grid,
            expressions=res.get("expressions") or norm_exprs or list(C04_DEFAULT_EXPRESSIONS),
            solid_cylinder=solid_cylinder,
            already_nondimensionalized=bool(nondimensionalize),
            axis_order=norm_axis,
            model_path=src_p,
            allow_overwrite=allow_overwrite,
        )

    if output_memmap_dir is not None:
        eff_u0 = float(u0) if u0 is not None else 1.0
        res["memmap_export"] = to_memmap_cache(
            out_p,
            output_memmap_dir,
            reynolds_number=reynolds_number,
            u0=eff_u0,
            diameter=float(diameter),
            rho=float(rho),
            p_inf=float(p_inf),
            times=res.get("times"),
            step_indices=res.get("solnums"),
            grid=grid,
            expressions=res.get("expressions") or norm_exprs or list(C04_DEFAULT_EXPRESSIONS),
            solid_cylinder=solid_cylinder,
            already_nondimensionalized=bool(nondimensionalize),
            axis_order=norm_axis,
            allow_overwrite=allow_overwrite,
        )

    return res


def register_tools(
    mcp: Any,
    server_module: Any,
    profile: ComsolVersionProfile,
    bridge_factory: Callable[[], Any],
) -> dict[str, Callable[..., Any]]:
    """Register binary flow-field export tools via server_registry hook."""
    del server_module

    def export_field_binary_tool(
        model_path: str,
        output_npy_path: str,
        dataset_tag: str = "auto",
        expressions: list[str] | None = None,
        solnums: str | list[int] = "auto",
        grid: dict[str, Any] | None = None,
        axis_order: str = "C_Z_Y_X",
        squeeze_t: bool = False,
        dtype: str = "float32",
        solid_cylinder: dict[str, Any] | None = None,
        meta_json_path: str | None = None,
        nondimensionalize: bool = False,
        u0: float | None = None,
        diameter: float = 0.30,
        rho: float = 1025.8944,
        p_inf: float = 0.0,
        reynolds_number: float | None = None,
        allow_overwrite: bool = False,
        output_hdf5_path: str | None = None,
        output_memmap_dir: str | None = None,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        """Export 2D/3D COMSOL field tensors directly via Java Interp API to a .npy binary file.

        Streams per-solnum evaluations into an IEEE-754 little-endian .npy v1.0 tensor
        (default C04 192x96x64 layout: C_Z_Y_X -> (T, 4, 64, 96, 192) for ['u','w','v','p'])
        with optional nondimensionalization, HDF5 v2.0 export, and BFloat16 Memmap caching.
        Returns compact metadata only; never emits raw tensor arrays into MCP JSON.
        """
        return run_guarded(
            "export_field_binary",
            export_field_binary,
            model_path=model_path,
            output_npy_path=output_npy_path,
            dataset_tag=dataset_tag,
            expressions=expressions,
            solnums=solnums,
            grid=grid,
            axis_order=axis_order,
            squeeze_t=squeeze_t,
            dtype=dtype,
            solid_cylinder=solid_cylinder,
            meta_json_path=meta_json_path,
            nondimensionalize=nondimensionalize,
            u0=u0,
            diameter=diameter,
            rho=rho,
            p_inf=p_inf,
            reynolds_number=reynolds_number,
            allow_overwrite=allow_overwrite,
            output_hdf5_path=output_hdf5_path,
            output_memmap_dir=output_memmap_dir,
            timeout_sec=timeout_sec,
            bridge_factory=bridge_factory,
            profile=profile,
        )

    mcp.add_tool(
        export_field_binary_tool,
        name="export_field_binary",
        description=export_field_binary_tool.__doc__ or "Export binary flow-field tensor to .npy",
    )
    return {"export_field_binary": export_field_binary_tool}


__all__ = [
    "C04_CHANNEL_NAMES",
    "C04_DEFAULT_EXPRESSIONS",
    "C04_SPATIAL_SHAPE",
    "C04_STATIC_SHAPE",
    "DEFAULT_2D_EXPRESSIONS",
    "HDF5_CHANNEL_NAMES",
    "VALID_AXIS_ORDERS",
    "bf16_u16_to_float32",
    "c04_default_grid",
    "c04_default_solid_cylinder",
    "export_field_binary",
    "float32_to_bf16_u16",
    "nondimensionalize_npy",
    "read_npy_header",
    "register_tools",
    "resolve_axis_coordinates",
    "to_hdf5_v2",
    "to_memmap_cache",
]
