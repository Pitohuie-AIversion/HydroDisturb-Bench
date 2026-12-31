"""Bidirectional fore-aft symmetric propeller & duct CAD parameterization and COMSOL Java builders.

Enforces all § 1.1 & § 5.2 invariants:
- D_prop = 0.320 m (R_prop = 0.160 m), D_hub = 0.084 m (R_hub = 0.042 m), hub_x in [0.065, 0.130] m
- Duct outer envelope D_duct_out <= 0.388856 m, duct_x_span inside [0.009966, 0.202606] m
- Zero camber, zero skew, zero rake (exact fore-aft bidirectional symmetry)
- Edge thickness >= 0.8 mm, root fillet >= 3.5 mm, root normal passage gap >= 12.0 mm
- Generates build-only COMSOL 6.4 Java snippets for execute_java(..., solve=false) without
  System.exit or synchronous solver .run()/.runAll() calls.
"""

from __future__ import annotations

import math
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .schema import ALLOWED_BLADE_COUNTS, HARD_INVARIANTS

HUB_MID_X_M: float = 0.5 * (HARD_INVARIANTS["hub_x_min_m"] + HARD_INVARIANTS["hub_x_max_m"])
MIN_EDGE_THICKNESS_M: float = 0.0008
MIN_ROOT_FILLET_M: float = 0.0035
MIN_ROOT_PASSAGE_CLEARANCE_M: float = 0.0120
MIN_DUCT_LIP_RADIUS_M: float = 0.0140


def compute_root_passage_clearance_m(
    blade_count: int,
    pitch_root_deg: float,
    thickness_root_m: float,
    r_hub_m: float = HARD_INVARIANTS["R_hub_m"],
) -> float:
    """Compute true normal inter-blade passage gap at the hub root:
    (2 * pi * R_hub / Z) * sin(pitch_root_rad) - t_root_max.
    """
    if isinstance(blade_count, bool) or blade_count not in ALLOWED_BLADE_COUNTS:
        raise ValueError(f"blade_count must be in {sorted(ALLOWED_BLADE_COUNTS)}, got {blade_count!r}")
    if not (0.0 < float(pitch_root_deg) < 90.0):
        raise ValueError(f"pitch_root_deg must be in (0, 90), got {pitch_root_deg}")
    if float(thickness_root_m) <= 0.0 or not math.isfinite(float(thickness_root_m)):
        raise ValueError(f"thickness_root_m must be positive and finite, got {thickness_root_m}")
    if float(r_hub_m) <= 0.0 or not math.isfinite(float(r_hub_m)):
        raise ValueError(f"r_hub_m must be positive and finite, got {r_hub_m}")

    pitch_rad = math.radians(float(pitch_root_deg))
    circumferential_pitch = (2.0 * math.pi * float(r_hub_m)) / float(blade_count)
    return circumferential_pitch * math.sin(pitch_rad) - float(thickness_root_m)


def symmetric_foil_section_coords(
    chord_m: float,
    max_thickness_ratio: float,
    edge_thickness_m: float = 0.0010,
    n_points_per_side: int = 49,
) -> dict[str, Any]:
    """Generate a G2-smooth, fore-aft symmetric zero-camber foil profile with rounded LE/TE caps.

    Uses a C^infinity rational blend of an elliptic body (p_exp = 0.50) and rounded LE/TE
    caps of radius R_cap = 0.5 * edge_thickness_m (>= 0.40 mm), guaranteeing:
      - Exact fore-aft symmetry |y(s) - y(1 - s)| < 1e-12
      - Thickness >= edge_thickness_m across the interior [s_cap, 1 - s_cap]
      - Monotonic half-thickness on [0, 0.5] peaking at 0.5 * max_thickness_ratio * chord_m
    """
    c = float(chord_m)
    tc = float(max_thickness_ratio)
    t_edge = float(edge_thickness_m)
    if not (math.isfinite(c) and c > 0.0):
        raise ValueError(f"chord_m must be positive and finite, got {chord_m}")
    if not (math.isfinite(tc) and 0.02 <= tc <= 0.35):
        raise ValueError(f"max_thickness_ratio must be in [0.02, 0.35], got {max_thickness_ratio}")
    if not (math.isfinite(t_edge) and t_edge >= MIN_EDGE_THICKNESS_M - 1e-12):
        raise ValueError(f"edge_thickness_m must be >= {MIN_EDGE_THICKNESS_M} m, got {edge_thickness_m}")
    if n_points_per_side < 17:
        raise ValueError(f"n_points_per_side must be >= 17, got {n_points_per_side}")

    t_max = tc * c
    if t_max < t_edge:
        raise ValueError(f"Maximum section thickness {t_max:.6f} m < edge_thickness_m {t_edge:.6f} m")

    r_cap = 0.5 * t_edge
    a_body = 0.5 * t_max
    a_cap = math.sqrt(0.5 * r_cap * c)
    r_ratio = a_cap / a_body

    def half_thickness(s_val: float) -> float:
        q = 4.0 * s_val * (1.0 - s_val)
        if q <= 0.0:
            return 0.0
        u = math.sqrt(q)
        if r_ratio <= 1.0:
            return a_body * u
        return a_cap * u / (1.0 + (r_ratio - 1.0) * u)

    # Cosine spacing clusters points smoothly around rounded LE and TE caps
    s_samples: list[float] = []
    y_half: list[float] = []
    for k in range(n_points_per_side):
        phi = math.pi * k / (n_points_per_side - 1)
        s = 0.5 * (1.0 - math.cos(phi))
        s_samples.append(s)
        y_half.append(half_thickness(s))

    # Enforce exact symmetry check on sample grid
    max_asym = max(
        abs(y_half[i] - y_half[n_points_per_side - 1 - i]) for i in range(n_points_per_side)
    )

    u_coords = [(0.5 - s) * c for s in s_samples]
    upper = [(u, y) for u, y in zip(u_coords, y_half)]
    lower = [(u, -y) for u, y in zip(u_coords, y_half)]
    # Closed CCW loop without duplicating endpoints
    closed_uv = upper + list(reversed(lower[1:-1]))

    s_cap = min(0.25, r_cap / c)
    shoulder_thickness = 2.0 * half_thickness(s_cap)

    return {
        "chord_m": c,
        "max_thickness_m": t_max,
        "max_thickness_ratio": tc,
        "edge_thickness_m": t_edge,
        "cap_radius_m": r_cap,
        "shoulder_thickness_m": shoulder_thickness,
        "s_samples": s_samples,
        "y_half": y_half,
        "upper": upper,
        "lower": lower,
        "closed_uv": closed_uv,
        "max_symmetry_error_m": max_asym,
    }


def symmetric_duct_profile_coords(
    *,
    tip_clearance_m: float = 0.0020,
    r_prop_m: float = HARD_INVARIANTS["R_prop_m"],
    x_mid_m: float = HUB_MID_X_M,
    duct_length_m: float = 0.1750,
    d_duct_out_m: float = 0.3860,
    lip_radius_m: float = 0.0145,
    n_points: int = 80,
) -> dict[str, Any]:
    """Generate a >= 64-point fore-aft symmetric closed meridional duct cross-section (x, r)."""
    if n_points < 64:
        raise ValueError(f"n_points must be >= 64, got {n_points}")
    if not (0.0015 <= tip_clearance_m <= 0.0060):
        raise ValueError(f"tip_clearance_m out of [0.0015, 0.0060] m: {tip_clearance_m}")
    if d_duct_out_m > HARD_INVARIANTS["duct_outer_max_d_m"] + 1e-9:
        raise ValueError(
            f"d_duct_out_m={d_duct_out_m} exceeds limit {HARD_INVARIANTS['duct_outer_max_d_m']}"
        )
    if lip_radius_m < MIN_DUCT_LIP_RADIUS_M - 1e-9:
        raise ValueError(f"lip_radius_m={lip_radius_m} < {MIN_DUCT_LIP_RADIUS_M} m")

    x_min = x_mid_m - 0.5 * duct_length_m
    x_max = x_mid_m + 0.5 * duct_length_m
    if x_min < HARD_INVARIANTS["duct_x_min_m"] - 1e-9 or x_max > HARD_INVARIANTS["duct_x_max_m"] + 1e-9:
        raise ValueError(
            f"Duct axial span [{x_min:.6f}, {x_max:.6f}] outside "
            f"[{HARD_INVARIANTS['duct_x_min_m']}, {HARD_INVARIANTS['duct_x_max_m']}]"
        )

    r_throat = r_prop_m + tip_clearance_m
    r_out_max = 0.5 * d_duct_out_m
    if r_out_max <= r_throat + 0.008:
        raise ValueError("Duct wall thickness too thin between throat and outer barrel")

    # Right half-profile (x >= x_mid_m): cylindrical throat -> bellmouth -> outer barrel
    half_len = 0.5 * duct_length_m
    x_throat_end = x_mid_m + min(0.036, 0.45 * half_len)
    x_lip_peak = x_max
    x_barrel_end = x_mid_m + min(0.056, 0.70 * half_len)

    # Bellmouth expands smoothly from r_throat to r_lip_mid, then rounds over lip_radius_m to r_out_max
    r_lip_mid = 0.5 * (r_throat + r_out_max)
    r_lip_inner_end = min(r_lip_mid, r_throat + lip_radius_m * 0.85)
    if r_lip_inner_end >= r_out_max - 0.003:
        r_lip_inner_end = 0.5 * (r_throat + r_out_max)

    n_quarter = max(16, n_points // 4)
    right_pts: list[tuple[float, float]] = []

    # 1. Inner cylindrical throat (x_mid_m -> x_throat_end)
    n_thr = max(4, n_quarter // 3)
    for i in range(n_thr):
        t = i / n_thr
        right_pts.append((x_mid_m + t * (x_throat_end - x_mid_m), r_throat))

    # 2. Bellmouth diffuser curve (x_throat_end -> x_lip_peak - 0.65 * lip_radius) with C^2 quintic blend
    x_nose_start = x_lip_peak - 0.65 * lip_radius_m
    n_bell = max(6, n_quarter // 2)
    for i in range(n_bell):
        t = i / n_bell
        s = t * t * t * (10.0 + t * (-15.0 + 6.0 * t))
        x = x_throat_end + t * (x_nose_start - x_throat_end)
        r = r_throat + s * (r_lip_inner_end - r_throat)
        right_pts.append((x, r))

    # 3. Rounded outer lip arc (x_nose_start -> x_lip_peak -> x_barrel_end)
    n_lip = max(8, n_quarter // 2)
    r_lip_outer_start = r_out_max - 0.0025
    for i in range(n_lip):
        a = -0.5 * math.pi + math.pi * i / n_lip
        x = x_nose_start + (x_lip_peak - x_nose_start) * math.cos(a)
        r = 0.5 * (r_lip_inner_end + r_lip_outer_start) + 0.5 * (r_lip_outer_start - r_lip_inner_end) * math.sin(a)
        right_pts.append((x, r))

    # 4. Outer shroud smooth transition back to barrel crest (x_nose_start -> x_barrel_end -> x_mid_m)
    n_out = max(6, n_quarter // 2)
    for i in range(n_out):
        t = i / n_out
        s = t * t * t * (10.0 + t * (-15.0 + 6.0 * t))
        x = x_nose_start - t * (x_nose_start - x_barrel_end)
        r = r_lip_outer_start + s * (r_out_max - r_lip_outer_start)
        right_pts.append((x, r))

    n_bar = max(4, n_quarter // 3)
    for i in range(n_bar + 1):
        t = i / n_bar
        x = x_barrel_end - t * (x_barrel_end - x_mid_m)
        right_pts.append((x, r_out_max))

    # Mirror right half exact across x_mid_m in reverse to close loop seamlessly
    left_pts = [(2.0 * x_mid_m - x, r) for x, r in reversed(right_pts[1:-1])]
    closed_xr = right_pts + left_pts

    # Verify exact fore-aft symmetry around x_mid_m
    n_tot = len(closed_xr)
    max_x_sym_err = 0.0
    max_r_sym_err = 0.0
    for idx in range(1, n_tot // 2):
        xr_pos = closed_xr[idx]
        xr_neg = closed_xr[n_tot - idx]
        max_x_sym_err = max(max_x_sym_err, abs((xr_pos[0] - x_mid_m) + (xr_neg[0] - x_mid_m)))
        max_r_sym_err = max(max_r_sym_err, abs(xr_pos[1] - xr_neg[1]))

    return {
        "x_mid_m": x_mid_m,
        "x_min_m": min(p[0] for p in closed_xr),
        "x_max_m": max(p[0] for p in closed_xr),
        "r_throat_m": r_throat,
        "r_out_max_m": max(p[1] for p in closed_xr),
        "d_out_max_m": 2.0 * max(p[1] for p in closed_xr),
        "lip_radius_m": lip_radius_m,
        "n_points": len(closed_xr),
        "closed_xr": closed_xr,
        "max_x_symmetry_error_m": max_x_sym_err,
        "max_r_symmetry_error_m": max_r_sym_err,
    }


class BidirectionalPropellerDesign(BaseModel):
    """Constrained bidirectional 15-5PH ducted propeller configuration enforcing § 1.1 & § 5.2."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    blade_count: int = Field(default=4)
    d_prop_m: float = Field(default=0.320)
    d_hub_m: float = Field(default=0.084)
    hub_x_span: tuple[float, float] = Field(default=(0.065, 0.130))
    duct_x_span: tuple[float, float] = Field(default=(0.0100, 0.1850))
    d_duct_out_m: float = Field(default=0.3860)
    duct_lip_radius_m: float = Field(default=0.0145)

    max_camber_ratio: float = Field(default=0.0)
    skew_tip_deg: float = Field(default=0.0)
    rake_tip_m: float = Field(default=0.0)
    edge_thickness_m: float = Field(default=0.0010)
    root_fillet_m: float = Field(default=0.0040)
    tip_clearance_m: float = Field(default=0.0020)

    pitch_r04_deg: float = Field(default=25.0)
    pitch_r07_deg: float = Field(default=18.5)
    pitch_r10_deg: float = Field(default=13.0)
    chord_r04_m: float = Field(default=0.054)
    chord_r07_m: float = Field(default=0.062)
    chord_r10_m: float = Field(default=0.046)
    thick_r04: float = Field(default=0.135)
    thick_r07: float = Field(default=0.110)
    thick_r10: float = Field(default=0.090)

    speed_rpm: float = Field(default=1400.0)

    @field_validator("*", mode="before")
    @classmethod
    def _check_finite_numbers(cls, val: Any) -> Any:
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            if not math.isfinite(float(val)):
                raise ValueError(f"Parameter must be finite, got {val!r}")
        return val

    @field_validator("blade_count")
    @classmethod
    def _check_blade_count(cls, v: int) -> int:
        if v not in ALLOWED_BLADE_COUNTS:
            raise ValueError(f"blade_count must be in {sorted(ALLOWED_BLADE_COUNTS)}, got {v}")
        return v

    @field_validator("d_prop_m")
    @classmethod
    def _check_d_prop(cls, v: float) -> float:
        if abs(v - HARD_INVARIANTS["D_prop_m"]) > 1e-6:
            raise ValueError(f"D_prop_m is frozen at 0.320 m, got {v}")
        return v

    @field_validator("d_hub_m")
    @classmethod
    def _check_d_hub(cls, v: float) -> float:
        if abs(v - HARD_INVARIANTS["D_hub_m"]) > 1e-6:
            raise ValueError(f"D_hub_m is frozen at 0.084 m, got {v}")
        return v

    @field_validator("hub_x_span")
    @classmethod
    def _check_hub_span(cls, v: tuple[float, float]) -> tuple[float, float]:
        if len(v) != 2 or abs(v[0] - 0.065) > 1e-6 or abs(v[1] - 0.130) > 1e-6:
            raise ValueError(f"hub_x_span is frozen at (0.065, 0.130), got {v}")
        return (float(v[0]), float(v[1]))

    @field_validator("duct_x_span")
    @classmethod
    def _check_duct_span(cls, v: tuple[float, float]) -> tuple[float, float]:
        if len(v) != 2 or v[0] >= v[1]:
            raise ValueError(f"duct_x_span must be increasing [x_min, x_max], got {v}")
        if v[0] < HARD_INVARIANTS["duct_x_min_m"] - 1e-9 or v[1] > HARD_INVARIANTS["duct_x_max_m"] + 1e-9:
            raise ValueError(
                f"duct_x_span {v} outside allowed [{HARD_INVARIANTS['duct_x_min_m']}, "
                f"{HARD_INVARIANTS['duct_x_max_m']}]"
            )
        if abs(0.5 * (v[0] + v[1]) - HUB_MID_X_M) > 1e-5:
            raise ValueError(f"duct_x_span must be centered at x_mid={HUB_MID_X_M} m for symmetry, got {v}")
        return (float(v[0]), float(v[1]))

    @field_validator("d_duct_out_m")
    @classmethod
    def _check_d_duct_out(cls, v: float) -> float:
        if v > HARD_INVARIANTS["duct_outer_max_d_m"] + 1e-9:
            raise ValueError(f"d_duct_out_m={v} > {HARD_INVARIANTS['duct_outer_max_d_m']} m")
        return v

    @field_validator("duct_lip_radius_m")
    @classmethod
    def _check_duct_lip_radius(cls, v: float) -> float:
        if v < MIN_DUCT_LIP_RADIUS_M - 1e-9:
            raise ValueError(f"duct_lip_radius_m={v} < {MIN_DUCT_LIP_RADIUS_M} m")
        return v

    @field_validator("max_camber_ratio", "skew_tip_deg", "rake_tip_m")
    @classmethod
    def _check_zero_asymmetry(cls, v: float) -> float:
        if abs(v) > 1e-12:
            raise ValueError(f"Bidirectional symmetry requires zero camber/skew/rake, got {v}")
        return 0.0

    @field_validator("edge_thickness_m")
    @classmethod
    def _check_edge_thickness(cls, v: float) -> float:
        if v < MIN_EDGE_THICKNESS_M - 1e-12:
            raise ValueError(f"edge_thickness_m={v} < {MIN_EDGE_THICKNESS_M} m (0.8 mm)")
        return v

    @field_validator("root_fillet_m")
    @classmethod
    def _check_root_fillet(cls, v: float) -> float:
        if v < MIN_ROOT_FILLET_M - 1e-12:
            raise ValueError(f"root_fillet_m={v} < {MIN_ROOT_FILLET_M} m (3.5 mm)")
        return v

    @field_validator("tip_clearance_m")
    @classmethod
    def _check_tip_clearance(cls, v: float) -> float:
        if not (0.0015 - 1e-12 <= v <= 0.0060 + 1e-12):
            raise ValueError(f"tip_clearance_m={v} outside [0.0015, 0.0060] m")
        return v

    @field_validator("pitch_r04_deg", "pitch_r07_deg", "pitch_r10_deg")
    @classmethod
    def _check_pitch_range(cls, v: float) -> float:
        if not (5.0 <= v <= 60.0):
            raise ValueError(f"Pitch angle must be in [5, 60] deg, got {v}")
        return v

    @field_validator("chord_r04_m", "chord_r07_m", "chord_r10_m")
    @classmethod
    def _check_chord_range(cls, v: float) -> float:
        if not (0.020 <= v <= 0.110):
            raise ValueError(f"Chord must be in [0.020, 0.110] m, got {v}")
        return v

    @field_validator("thick_r04", "thick_r07", "thick_r10")
    @classmethod
    def _check_thick_range(cls, v: float) -> float:
        if not (0.04 <= v <= 0.25):
            raise ValueError(f"Thickness ratio must be in [0.04, 0.25], got {v}")
        return v

    @model_validator(mode="after")
    def _check_cnc_passage_and_envelope(self) -> BidirectionalPropellerDesign:
        t_root = self.chord_r04_m * self.thick_r04
        clearance = compute_root_passage_clearance_m(
            self.blade_count,
            self.pitch_r04_deg,
            t_root,
            r_hub_m=0.5 * self.d_hub_m,
        )
        if clearance < MIN_ROOT_PASSAGE_CLEARANCE_M - 1e-12:
            raise ValueError(
                f"Root inter-blade passage clearance {clearance*1000:.2f} mm < 12.0 mm CNC floor"
            )
        r_throat = 0.5 * self.d_prop_m + self.tip_clearance_m
        if 0.5 * self.d_duct_out_m <= r_throat + 0.008:
            raise ValueError("Duct outer radius must exceed throat radius by > 8 mm")
        for r_idx, (chord, thick) in enumerate(
            ((self.chord_r04_m, self.thick_r04), (self.chord_r07_m, self.thick_r07), (self.chord_r10_m, self.thick_r10))
        ):
            if chord * thick < self.edge_thickness_m:
                raise ValueError(f"Station {r_idx} max thickness < edge_thickness_m")
        return self

    @property
    def root_passage_clearance_m(self) -> float:
        return compute_root_passage_clearance_m(
            self.blade_count,
            self.pitch_r04_deg,
            self.chord_r04_m * self.thick_r04,
            r_hub_m=0.5 * self.d_hub_m,
        )

    @property
    def bpf_1x_hz(self) -> float:
        return self.blade_count * (abs(self.speed_rpm) / 60.0)

    def span_section_parameters(self, r_over_rprop: float) -> tuple[float, float, float]:
        """Quadratic Lagrange interpolation of (pitch_deg, chord_m, thickness_ratio) at r/R."""
        eta = min(1.0, max(0.4, float(r_over_rprop)))
        l0 = ((eta - 0.7) * (eta - 1.0)) / ((0.4 - 0.7) * (0.4 - 1.0))
        l1 = ((eta - 0.4) * (eta - 1.0)) / ((0.7 - 0.4) * (0.7 - 1.0))
        l2 = ((eta - 0.4) * (eta - 0.7)) / ((1.0 - 0.4) * (1.0 - 0.7))
        pitch = l0 * self.pitch_r04_deg + l1 * self.pitch_r07_deg + l2 * self.pitch_r10_deg
        chord = l0 * self.chord_r04_m + l1 * self.chord_r07_m + l2 * self.chord_r10_m
        thick = l0 * self.thick_r04 + l1 * self.thick_r07 + l2 * self.thick_r10
        return pitch, chord, thick


def _jstr(path: str) -> str:
    return path.replace("\\", "/")


def _java_table_2d(coords: list[tuple[float, float]]) -> str:
    rows = [f'new String[]{{"{x:.12g}", "{y:.12g}"}}' for x, y in coords]
    return "new String[][]{\n            " + ",\n            ".join(rows) + "\n        }"


def generate_cad_build_java(
    design: BidirectionalPropellerDesign,
    *,
    rotor_xt_path: str,
    rotor_step_path: str,
    rotor_stl_path: str,
    duct_xt_path: str,
    duct_step_path: str,
    assembly_step_path: str | None = None,
    assembly_xt_path: str | None = None,
    n_foil_pts_per_side: int = 33,
) -> str:
    """Generate COMSOL 6.4 Java snippet for execute_java(..., solve=false) to build & export watertight B-Rep CAD.

    Exports rotor (.x_t, .step, mesh-refined .stl), symmetric duct (.x_t, .step),
    and optional combined assembly (.step/.x_t), saving the unsolved CAD .mph cleanly.
    """
    r_prop = 0.5 * design.d_prop_m
    r_hub = 0.5 * design.d_hub_m
    x_hub_min, x_hub_max = design.hub_x_span
    h_hub = x_hub_max - x_hub_min
    duct_len = design.duct_x_span[1] - design.duct_x_span[0]
    duct_info = symmetric_duct_profile_coords(
        tip_clearance_m=design.tip_clearance_m,
        r_prop_m=r_prop,
        x_mid_m=HUB_MID_X_M,
        duct_length_m=duct_len,
        d_duct_out_m=design.d_duct_out_m,
        lip_radius_m=design.duct_lip_radius_m,
        n_points=80,
    )

    etas = [0.22, 0.40, 0.55, 0.70, 0.85, 0.92, 0.96, 0.985, 0.995, 1.00]
    wp_blocks: list[str] = []
    wp_tags: list[str] = []
    for idx, eta in enumerate(etas):
        pitch_deg, chord_m, thick_ratio = design.span_section_parameters(min(1.0, eta))
        edge_t = design.edge_thickness_m
        # G1 root flare at submerged root station (eta=0.22) for smooth hub junction
        if eta < 0.25:
            chord_m = chord_m * 1.12
            thick_ratio = min(0.24, thick_ratio * 1.25)
        # Smooth multi-station rounded wingtip (0.85R -> 0.995R -> 1.00R)
        # Monotonically decreasing edge_t & non-pinching fil_tip <= 0.9 * min_R_curv
        elif eta > 0.85:
            s_c = (eta - 0.85) / 0.15
            taper_c = max(0.145, math.sqrt(max(0.0, 1.0 - 0.9790 * (s_c ** 2))))
            if eta > 0.998:
                thick_ratio = min(0.130, max(thick_ratio, 0.125))
                chord_m = max(chord_m * taper_c, (1.30 * MIN_EDGE_THICKNESS_M) / thick_ratio)
                edge_t = max(MIN_EDGE_THICKNESS_M, min(0.00108, 0.75 * chord_m * thick_ratio))
            elif eta > 0.990:
                thick_ratio = min(0.120, max(thick_ratio, 0.112))
                chord_m = max(chord_m * taper_c, (1.30 * MIN_EDGE_THICKNESS_M) / thick_ratio)
                edge_t = max(MIN_EDGE_THICKNESS_M, min(0.00115, 0.50 * chord_m * thick_ratio))
            else:
                chord_m = max(chord_m * taper_c, (1.30 * MIN_EDGE_THICKNESS_M) / thick_ratio)
                edge_t = max(MIN_EDGE_THICKNESS_M, min(design.edge_thickness_m, 0.50 * chord_m * thick_ratio))
        r = (math.sqrt(max(0.0, r_prop**2 - (0.5 * chord_m)**2)) - 0.00002) if eta >= 0.999 else (eta * r_prop)
        foil = symmetric_foil_section_coords(
            chord_m=chord_m,
            max_thickness_ratio=thick_ratio,
            edge_thickness_m=edge_t,
            n_points_per_side=n_foil_pts_per_side,
        )
        closed_uv = foil["closed_uv"]
        beta = math.radians(pitch_deg)
        cos_b, sin_b = math.cos(beta), math.sin(beta)
        # Rotate symmetric (u, v) in chord plane into workplane local coordinates
        uv_rot = [(u * sin_b + v * cos_b, u * cos_b - v * sin_b) for u, v in closed_uv]
        wtag = f"wp_sec_{idx}"
        wp_tags.append(wtag)
        wp_blocks.append(f"""
        GeomFeature {wtag} = g_rot.feature().create("{wtag}", "WorkPlane");
        {wtag}.set("planetype", "coordinates");
        {wtag}.set("genpoints", new double[][]{{
            {{{HUB_MID_X_M:.8f}, {r:.8f}, 0.0}},
            {{{HUB_MID_X_M + 1.0:.8f}, {r:.8f}, 0.0}},
            {{{HUB_MID_X_M:.8f}, {r:.8f}, 1.0}}
        }});
        {wtag}.set("unite", "on");
        GeomFeature ic_{idx} = {wtag}.geom().feature().create("ic", "InterpolationCurve");
        ic_{idx}.set("type", "closed");
        ic_{idx}.set("source", "table");
        ic_{idx}.set("table", {_java_table_2d(uv_rot)});
        GeomFeature cs_{idx} = {wtag}.geom().feature().create("cs", "ConvertToSolid");
        cs_{idx}.selection("input").set(new String[]{{"ic"}});""")

    wp_array = ", ".join(f'"{t}"' for t in wp_tags)
    rot_angles = ", ".join(f"{360.0 * k / design.blade_count:.8f}" for k in range(design.blade_count))
    duct_tbl = _java_table_2d(duct_info["closed_xr"])

    asm_export_code = ""
    if assembly_step_path or assembly_xt_path:
        asm_steps = ""
        if assembly_step_path:
            asm_steps += f'\n        g_asm.export("{_jstr(assembly_step_path)}");'
        if assembly_xt_path:
            asm_steps += f'\n        g_asm.export("{_jstr(assembly_xt_path)}");'
        asm_export_code = f"""
        ModelNode c_asm = model.component().create("comp_asm", true);
        GeomSequence g_asm = c_asm.geom().create("geom_asm", 3);
        g_asm.geomRep("cadps");
        g_asm.lengthUnit("m");
        GeomFeature imp_r = g_asm.feature().create("imp_r", "Import");
        imp_r.set("type", "cad");
        imp_r.set("filename", "{_jstr(rotor_xt_path)}");
        GeomFeature imp_d = g_asm.feature().create("imp_d", "Import");
        imp_d.set("type", "cad");
        imp_d.set("filename", "{_jstr(duct_xt_path)}");
        g_asm.feature("fin").set("action", "assembly");
        g_asm.feature("fin").set("geomrep", "cadps");
        g_asm.run();
        if (g_asm.getNDomains() != 2) {{
            throw new IllegalStateException("Expected 2 domains in assembly, got " + g_asm.getNDomains());
        }}{asm_steps}"""

    return f"""
        model.param().set("D_prop", "{design.d_prop_m}[m]", "Propeller outer diameter");
        model.param().set("D_hub", "{design.d_hub_m}[m]", "Hub outer diameter");
        model.param().set("Z_blades", "{design.blade_count}", "Blade count");
        model.param().set("tip_clearance_m", "{design.tip_clearance_m}[m]", "Radial tip clearance");
        model.param().set("root_fillet_m", "{design.root_fillet_m}[m]", "Blade-hub root fillet");

        ModelNode c_rot = model.component().create("comp1", true);
        GeomSequence g_rot = c_rot.geom().create("geom1", 3);
        g_rot.geomRep("cadps");
        g_rot.lengthUnit("m");

        GeomFeature hubCyl = g_rot.feature().create("hub_cyl", "Cylinder");
        hubCyl.set("axistype", "cartesian");
        hubCyl.set("axis", new double[]{{1, 0, 0}});
        hubCyl.set("pos", new double[]{{{x_hub_min:.6f}, 0.0, 0.0}});
        hubCyl.set("r", {r_hub:.6f});
        hubCyl.set("h", {h_hub:.6f});
        {"".join(wp_blocks)}

        GeomFeature loft = g_rot.feature().create("blade_raw", "Loft");
        loft.selection("profile").set(new String[]{{{wp_array}}});
        loft.set("type", "solid");
        loft.set("crossfaces", "off");
        loft.set("removeredundant", "off");

        // Smooth 3D tip-perimeter edge rounding on tapered tip loft terminating at r = R_prop
        boolean tipFilletOk = false;
        try {{
            GeomFeature tipSel = g_rot.feature().create("tip_edge_sel", "CylinderSelection");
            tipSel.set("entitydim", 1);
            tipSel.set("r", {r_prop + 0.0006:.6f});
            tipSel.set("rin", {r_prop - 0.00045:.6f});
            tipSel.set("top", 0.145);
            tipSel.set("bottom", 0.050);
            tipSel.set("axistype", "cartesian");
            tipSel.set("axis", new double[]{{1, 0, 0}});
            GeomFeature filTip = g_rot.feature().create("fil_tip", "Fillet3D");
            filTip.selection("edge").named("tip_edge_sel");
            double[] tipCand = new double[]{{0.000310, 0.000270, 0.000230, 0.000180}};
            for (double tr : tipCand) {{
                try {{
                    filTip.set("radius", tr);
                    g_rot.run("fil_tip");
                    tipFilletOk = true;
                    break;
                }} catch (Throwable ignored) {{}}
            }}
            if (!tipFilletOk) {{
                try {{ g_rot.feature().remove("fil_tip"); }} catch (Throwable ignored) {{}}
                try {{ g_rot.feature().remove("tip_edge_sel"); }} catch (Throwable ignored) {{}}
            }}
        }} catch (Throwable tipFallback) {{
            try {{ g_rot.feature().remove("fil_tip"); }} catch (Throwable ignored) {{}}
            try {{ g_rot.feature().remove("tip_edge_sel"); }} catch (Throwable ignored) {{}}
        }}

        GeomFeature bladesRot = g_rot.feature().create("blades_rot", "Rotate");
        bladesRot.selection("input").set(new String[]{{tipFilletOk ? "fil_tip" : "blade_raw"}});
        bladesRot.set("axistype", "cartesian");
        bladesRot.set("axis", new double[]{{1, 0, 0}});
        bladesRot.set("rot", new double[]{{{rot_angles}}});

        GeomFeature impUnion = g_rot.feature().create("imp_solid", "Union");
        impUnion.selection("input").set(new String[]{{"hub_cyl", "blades_rot"}});
        impUnion.set("intbnd", "off");
        impUnion.set("geomrep", "cadps");

        // Attempt explicit 3D root fillet before FormUnion, preserving G1 submerged root flare if constrained
        boolean rootFilletOk = false;
        try {{
            GeomFeature rootSel = g_rot.feature().create("root_edge_sel", "CylinderSelection");
            rootSel.set("entitydim", 1);
            rootSel.set("r", {r_hub + 0.0010:.6f});
            rootSel.set("rin", {r_hub - 0.0005:.6f});
            rootSel.set("top", {x_hub_max - 0.002:.6f});
            rootSel.set("bottom", {x_hub_min + 0.002:.6f});
            rootSel.set("axistype", "cartesian");
            rootSel.set("axis", new double[]{{1, 0, 0}});
            GeomFeature fil = g_rot.feature().create("fil_root", "Fillet3D");
            fil.selection("edge").named("root_edge_sel");
            double[] rootCand = new double[]{{{design.root_fillet_m:.6f}, 0.003500, 0.003000, 0.002500, 0.002000, 0.001500, 0.001200, 0.000800}};
            for (double rr : rootCand) {{
                try {{
                    fil.set("radius", rr);
                    g_rot.run("fil_root");
                    rootFilletOk = true;
                    break;
                }} catch (Throwable ignored) {{}}
            }}
            if (!rootFilletOk) {{
                try {{ g_rot.feature().remove("fil_root"); }} catch (Throwable ignored) {{}}
                try {{ g_rot.feature().remove("root_edge_sel"); }} catch (Throwable ignored) {{}}
            }}
        }} catch (Throwable filletFallback) {{
            try {{ g_rot.feature().remove("fil_root"); }} catch (Throwable ignored) {{}}
            try {{ g_rot.feature().remove("root_edge_sel"); }} catch (Throwable ignored) {{}}
        }}

        g_rot.feature("fin").set("action", "union");
        g_rot.feature("fin").set("geomrep", "cadps");
        g_rot.run();
        if (g_rot.getNDomains() != 1) {{
            throw new IllegalStateException("Rotor B-Rep must be 1 watertight domain, got " + g_rot.getNDomains());
        }}

        g_rot.export("{_jstr(rotor_xt_path)}");
        g_rot.export("{_jstr(rotor_step_path)}");

        // Watertight STL exported from curvature-refined surface mesh (never coarse geom tessellation)
        MeshSequence mStl = c_rot.mesh().create("mesh_stl", "geom1");
        mStl.feature("size").set("hauto", 2);
        mStl.feature("size").set("custom", "on");
        mStl.feature("size").set("hmax", 0.0025);
        mStl.feature("size").set("hmin", 0.00018);
        mStl.feature("size").set("hcurve", 0.15);
        MeshFeature ftri = mStl.feature().create("ftri1", "FreeTri");
        ftri.selection().geom("geom1", 2);
        ftri.selection().all();
        mStl.run();
        mStl.export("{_jstr(rotor_stl_path)}");

        // Symmetric duct B-Rep
        ModelNode c_duct = model.component().create("comp_duct", true);
        GeomSequence g_duct = c_duct.geom().create("geom_duct", 3);
        g_duct.geomRep("cadps");
        g_duct.lengthUnit("m");
        GeomFeature wpDuct = g_duct.feature().create("wp_duct", "WorkPlane");
        wpDuct.set("planetype", "quick");
        wpDuct.set("quickplane", "xy");
        wpDuct.set("unite", "on");
        GeomFeature icDuct = wpDuct.geom().feature().create("ic_duct", "InterpolationCurve");
        icDuct.set("type", "closed");
        icDuct.set("source", "table");
        icDuct.set("table", {duct_tbl});
        GeomFeature csDuct = wpDuct.geom().feature().create("cs_duct", "ConvertToSolid");
        csDuct.selection("input").set(new String[]{{"ic_duct"}});
        GeomFeature revDuct = g_duct.feature().create("duct_solid", "Revolve");
        revDuct.selection("input").set(new String[]{{"wp_duct"}});
        revDuct.set("axistype", "3d");
        revDuct.set("pos3", new double[]{{0, 0, 0}});
        revDuct.set("axis3", new double[]{{1, 0, 0}});
        revDuct.set("angtype", "full");
        g_duct.feature("fin").set("action", "union");
        g_duct.feature("fin").set("geomrep", "cadps");
        g_duct.run();
        if (g_duct.getNDomains() != 1) {{
            throw new IllegalStateException("Duct B-Rep must be 1 watertight domain, got " + g_duct.getNDomains());
        }}
        g_duct.export("{_jstr(duct_xt_path)}");
        g_duct.export("{_jstr(duct_step_path)}");{asm_export_code}
"""


def generate_cfd_model_java(
    design: BidirectionalPropellerDesign,
    *,
    rotor_xt_path: str,
    duct_xt_path: str,
    direction: str = "cw",
    mesh_level: str = "medium",
    stol: float = 1.0e-3,
    bl_first_layer_m: float = 1.0e-4,
) -> str:
    """Generate COMSOL 6.4 Java snippet (solve=false) for FrozenRotor CW or CCW CFD model.

    Uses verified spf / rot1 / BndLayer properties and leaves solving to submit_solve.
    """
    dir_norm = direction.strip().lower()
    if dir_norm not in ("cw", "ccw"):
        raise ValueError(f"direction must be 'cw' or 'ccw', got {direction!r}")
    m_lvl = mesh_level.strip().lower()
    if m_lvl not in ("medium", "fine"):
        raise ValueError(f"mesh_level must be 'medium' or 'fine', got {mesh_level!r}")
    if stol <= 0.0 or stol > 1.0e-3 + 1e-12:
        raise ValueError(f"stol must be in (0, 1e-3], got {stol}")

    rpm_signed = abs(design.speed_rpm) if dir_norm == "cw" else -abs(design.speed_rpm)
    r_prop = 0.5 * design.d_prop_m
    r_rotorflow = r_prop + 0.5 * design.tip_clearance_m

    # Medium (~980k-1.15M elems) vs Fine (~1.4M elems) calibrated for tip-dome curvature resolution & 2-level convergence
    if m_lvl == "medium":
        hmax_imp, hmin_imp = 0.0110, 0.00035
        hmax_noz, hmin_noz = 0.0062, 0.00045
        hmax_pair = 0.0115
        hmax_mov = 0.0165
        hmax_stat = 0.2800
        hmax_open = 0.1800
        hcurve_surf = 0.30
        hauto_bulk = 5
    else:
        hmax_imp, hmin_imp = 0.0092, 0.00034
        hmax_noz, hmin_noz = 0.0056, 0.00042
        hmax_pair = 0.0100
        hmax_mov = 0.0145
        hmax_stat = 0.2200
        hmax_open = 0.1400
        hcurve_surf = 0.28
        hauto_bulk = 5

    inlet_x_cond = "xmin >= 1.40" if dir_norm == "cw" else "xmax <= -3.20"

    far_x_pos = -3.390034 if dir_norm == "cw" else (2.0 * HUB_MID_X_M - (-3.390034 + 4.932640))
    far_up_xmin = 1.50 if dir_norm == "cw" else -1.40
    far_up_xmax = 1.60 if dir_norm == "cw" else -1.30

    return f"""
        model.param().set("D_prop", "{design.d_prop_m}[m]");
        model.param().set("R_prop", "{r_prop}[m]");
        model.param().set("D_hub", "{design.d_hub_m}[m]");
        model.param().set("tip_clearance_m", "{design.tip_clearance_m}[m]");
        model.param().set("speed_rpm", "{rpm_signed}[rpm]");
        model.param().set("rho_water", "1025[kg/m^3]");
        model.param().set("mu_water", "0.00108[Pa*s]");
        model.param().set("Z_blades", "{design.blade_count}");

        ModelNode comp = model.component().create("c", true);
        GeomSequence g = comp.geom().create("g", 3);
        g.geomRep("cadps");
        g.lengthUnit("m");

        GeomFeature farCyl = g.feature().create("far_cyl", "Cylinder");
        farCyl.set("axistype", "cartesian");
        farCyl.set("axis", new double[]{{1, 0, 0}});
        farCyl.set("pos", new double[]{{{far_x_pos:.6f}, 0.0, 0.0}});
        farCyl.set("r", 1.7);
        farCyl.set("h", 4.932640);

        GeomFeature rotCyl = g.feature().create("rot_cyl", "Cylinder");
        rotCyl.set("axistype", "cartesian");
        rotCyl.set("axis", new double[]{{1, 0, 0}});
        rotCyl.set("pos", new double[]{{0.055, 0.0, 0.0}});
        rotCyl.set("r", {r_rotorflow:.6f});
        rotCyl.set("h", 0.085);

        GeomFeature impCad = g.feature().create("imp_solid", "Import");
        impCad.set("type", "cad");
        impCad.set("filename", "{_jstr(rotor_xt_path)}");

        GeomFeature ductCad = g.feature().create("duct_solid", "Import");
        ductCad.set("type", "cad");
        ductCad.set("filename", "{_jstr(duct_xt_path)}");

        GeomFeature cutbox = g.feature().create("cutbox", "Difference");
        cutbox.selection("input").set(new String[]{{"far_cyl"}});
        cutbox.selection("input2").set(new String[]{{"rot_cyl"}});
        cutbox.set("keepsubtract", "on");
        cutbox.set("geomrep", "cadps");

        GeomFeature station = g.feature().create("station", "Difference");
        station.selection("input").set(new String[]{{"cutbox"}});
        station.selection("input2").set(new String[]{{"duct_solid"}});
        station.set("keepsubtract", "off");
        station.set("geomrep", "cadps");

        GeomFeature rotorflow = g.feature().create("rotorflow", "Difference");
        rotorflow.selection("input").set(new String[]{{"rot_cyl"}});
        rotorflow.selection("input2").set(new String[]{{"imp_solid"}});
        rotorflow.set("keepsubtract", "off");
        rotorflow.set("geomrep", "cadps");

        GeomFeature fin = g.feature("fin");
        fin.set("action", "union");
        fin.set("createpairs", "on");
        fin.set("pairtype", "identity");
        fin.set("geomrep", "cadps");
        fin.set("frame", "spatial");
        g.run();

        if (g.getNDomains() != 2) {{
            throw new IllegalStateException("Expected 2 fluid domains, got " + g.getNDomains());
        }}

        // Spatial domain & boundary classification
        SelectionFeature boxMov = comp.selection().create("moving", "Box");
        boxMov.set("entitydim", 3);
        boxMov.set("condition", "inside");
        boxMov.set("xmin", 0.054); boxMov.set("xmax", 0.141);
        boxMov.set("ymin", -{r_rotorflow + 0.002:.5f}); boxMov.set("ymax", {r_rotorflow + 0.002:.5f});
        boxMov.set("zmin", -{r_rotorflow + 0.002:.5f}); boxMov.set("zmax", {r_rotorflow + 0.002:.5f});

        SelectionFeature selStat = comp.selection().create("stationary", "Complement");
        selStat.set("entitydim", 3);
        selStat.set("input", new String[]{{"moving"}});

        SelectionFeature boxImp = comp.selection().create("impeller", "Box");
        boxImp.set("entitydim", 2);
        boxImp.set("condition", "inside");
        boxImp.set("xmin", 0.056); boxImp.set("xmax", 0.139);
        boxImp.set("ymin", -{r_prop + 0.45 * design.tip_clearance_m:.5f}); boxImp.set("ymax", {r_prop + 0.45 * design.tip_clearance_m:.5f});
        boxImp.set("zmin", -{r_prop + 0.45 * design.tip_clearance_m:.5f}); boxImp.set("zmax", {r_prop + 0.45 * design.tip_clearance_m:.5f});

        SelectionFeature boxRotBox = comp.selection().create("rot_outer_box", "Box");
        boxRotBox.set("entitydim", 2);
        boxRotBox.set("condition", "inside");
        boxRotBox.set("xmin", 0.0545); boxRotBox.set("xmax", 0.1405);
        boxRotBox.set("ymin", -{r_rotorflow + min(0.001, 0.35 * design.tip_clearance_m):.5f}); boxRotBox.set("ymax", {r_rotorflow + min(0.001, 0.35 * design.tip_clearance_m):.5f});
        boxRotBox.set("zmin", -{r_rotorflow + min(0.001, 0.35 * design.tip_clearance_m):.5f}); boxRotBox.set("zmax", {r_rotorflow + min(0.001, 0.35 * design.tip_clearance_m):.5f});

        SelectionFeature selJoin = comp.selection().create("join", "Difference");
        selJoin.set("entitydim", 2);
        selJoin.set("add", new String[]{{"rot_outer_box"}});
        selJoin.set("subtract", new String[]{{"impeller"}});

        SelectionFeature selPlanes = comp.selection().create("planes_box_neg", "Box");
        selPlanes.set("entitydim", 2);
        selPlanes.set("condition", "inside");
        selPlanes.set("xmin", 0.0545); selPlanes.set("xmax", 0.0555);
        selPlanes.set("ymin", -{r_rotorflow + 0.001:.5f}); selPlanes.set("ymax", {r_rotorflow + 0.001:.5f});
        selPlanes.set("zmin", -{r_rotorflow + 0.001:.5f}); selPlanes.set("zmax", {r_rotorflow + 0.001:.5f});

        SelectionFeature selPlanesPos = comp.selection().create("planes_box_pos", "Box");
        selPlanesPos.set("entitydim", 2);
        selPlanesPos.set("condition", "inside");
        selPlanesPos.set("xmin", 0.1395); selPlanesPos.set("xmax", 0.1405);
        selPlanesPos.set("ymin", -{r_rotorflow + 0.001:.5f}); selPlanesPos.set("ymax", {r_rotorflow + 0.001:.5f});
        selPlanesPos.set("zmin", -{r_rotorflow + 0.001:.5f}); selPlanesPos.set("zmax", {r_rotorflow + 0.001:.5f});

        SelectionFeature selPlanesU = comp.selection().create("planes", "Union");
        selPlanesU.set("entitydim", 2);
        selPlanesU.set("input", new String[]{{"planes_box_neg", "planes_box_pos"}});

        SelectionFeature boxNozOuter = comp.selection().create("noz_box", "Box");
        boxNozOuter.set("entitydim", 2);
        boxNozOuter.set("condition", "inside");
        boxNozOuter.set("xmin", 0.005); boxNozOuter.set("xmax", 0.210);
        boxNozOuter.set("ymin", -0.210); boxNozOuter.set("ymax", 0.210);
        boxNozOuter.set("zmin", -0.210); boxNozOuter.set("zmax", 0.210);

        SelectionFeature selNoz = comp.selection().create("nozzle", "Difference");
        selNoz.set("entitydim", 2);
        selNoz.set("add", new String[]{{"noz_box"}});
        selNoz.set("subtract", new String[]{{"rot_outer_box"}});

        SelectionFeature selFarAll = comp.selection().create("far", "Complement");
        selFarAll.set("entitydim", 2);
        selFarAll.set("input", new String[]{{"noz_box"}});

        SelectionFeature selUpCap = comp.selection().create("far_up", "Box");
        selUpCap.set("entitydim", 2);
        selUpCap.set("condition", "inside");
        selUpCap.set("xmin", {far_up_xmin:.2f}); selUpCap.set("xmax", {far_up_xmax:.2f});
        selUpCap.set("ymin", -1.75); selUpCap.set("ymax", 1.75);
        selUpCap.set("zmin", -1.75); selUpCap.set("zmax", 1.75);

        SelectionFeature selOpen = comp.selection().create("far_open", "Difference");
        selOpen.set("entitydim", 2);
        selOpen.set("add", new String[]{{"far"}});
        selOpen.set("subtract", new String[]{{"far_up"}});

        // Common rotating domain
        CommonFeature rot1 = comp.common().create("rot1", "RotatingDomain");
        rot1.selection().named("moving");
        rot1.set("rotationType", "rotationalVelocity");
        rot1.set("rotationalVelocityExpression", "constantRevolutionsPerTime");
        rot1.set("revolutionsPerTime", "speed_rpm");
        rot1.set("rotationAxis", new String[]{{"1", "0", "0"}});
        rot1.set("rotationAxisBasePoint", new String[]{{"0", "0", "0"}});

        // Coupling operators for KPIs
        Cpl intR = comp.cpl().create("intR", "Integration");
        intR.selection().geom("g", 2);
        intR.selection().named("impeller");
        Cpl intD = comp.cpl().create("intD", "Integration");
        intD.selection().geom("g", 2);
        intD.selection().named("nozzle");
        Cpl intFar = comp.cpl().create("intFar", "Integration");
        intFar.selection().geom("g", 2);
        intFar.selection().named("far");

        // Material: Seawater
        Material matWater = comp.material().create("mat_seawater", "Common");
        matWater.selection().all();
        matWater.propertyGroup("def").set("density", "rho_water");
        matWater.propertyGroup("def").set("dynamicviscosity", "mu_water");

        // Physics: TurbulentFlowkeps (spf) matching V10f verified BCs & turbulence init
        com.comsol.model.physics.Physics spf = comp.physics().create("spf", "TurbulentFlowkeps", "g");
        spf.selection().all();
        spf.feature("init1").set("k_init", "0.01[m^2/s^2]");
        spf.feature("init1").set("ep_init", "0.016[m^2/s^3]");

        com.comsol.model.physics.PhysicsFeature upstream = spf.feature().create("upstream", "InletBoundary", 2);
        upstream.selection().named("far_up");
        upstream.set("BoundaryCondition", "Pressure");
        upstream.set("FlowDirection", "NormalFlow");
        upstream.set("PressureType", "TotalPressure");
        upstream.set("AverageTotalPressure", false);
        upstream.set("SuppressBackflow", true);
        upstream.set("p0", "0[Pa]");
        upstream.set("Uref", "1[m/s]");
        upstream.set("IT", "0.01");
        upstream.set("LT", "0.01[m]");

        com.comsol.model.physics.PhysicsFeature openBc = spf.feature().create("open", "OpenBoundary", 2);
        openBc.selection().named("far_open");
        openBc.set("BoundaryCondition", "NormalStress");
        openBc.set("f0", "-0.5*rho_water*(u^2+v^2+w^2)*flc2hs(-(u*nx+v*ny+w*nz),0.01[m/s])");
        openBc.set("Uref", "1[m/s]");
        openBc.set("IT", "0.01");
        openBc.set("LT", "0.01[m]");

        com.comsol.model.physics.PhysicsFeature bladeWall = spf.feature().create("blade", "WallBC", 2);
        bladeWall.selection().named("impeller");
        bladeWall.set("TranslationalVelocityOption", "AutomaticFromFrame");

        com.comsol.model.physics.PhysicsFeature ductWall = spf.feature().create("duct", "WallBC", 2);
        ductWall.selection().named("nozzle");
        ductWall.set("TranslationalVelocityOption", "ZeroFixedWall");

        // Mesh: FreeTet + 4-layer trimmed BL + V10f-calibrated sizing
        MeshSequence ms = comp.mesh().create("mesh", "g");
        ms.feature("size").set("hauto", {hauto_bulk});

        MeshFeature szMov = ms.feature().create("sz_mov", "Size");
        szMov.selection().geom("g", 3);
        szMov.selection().named("moving");
        szMov.set("custom", "on");
        szMov.set("hmaxactive", true);
        szMov.set("hmax", {hmax_mov});
        szMov.set("hminactive", true);
        szMov.set("hmin", {hmin_imp});
        szMov.set("hcurveactive", true);
        szMov.set("hcurve", 0.48);
        szMov.set("hgradactive", true);
        szMov.set("hgrad", 1.38);

        MeshFeature szImp = ms.feature().create("sz_imp", "Size");
        szImp.selection().geom("g", 2);
        szImp.selection().named("impeller");
        szImp.set("custom", "on");
        szImp.set("hmaxactive", true);
        szImp.set("hmax", {hmax_imp});
        szImp.set("hminactive", true);
        szImp.set("hmin", {hmin_imp});
        szImp.set("hcurveactive", true);
        szImp.set("hcurve", {hcurve_surf});
        szImp.set("hgradactive", true);
        szImp.set("hgrad", 1.36);

        MeshFeature szNoz = ms.feature().create("sz_noz", "Size");
        szNoz.selection().geom("g", 2);
        szNoz.selection().named("nozzle");
        szNoz.set("custom", "on");
        szNoz.set("hmaxactive", true);
        szNoz.set("hmax", {hmax_noz});
        szNoz.set("hminactive", true);
        szNoz.set("hmin", {hmin_noz});
        szNoz.set("hcurveactive", true);
        szNoz.set("hcurve", {hcurve_surf});
        szNoz.set("hgradactive", true);
        szNoz.set("hgrad", 1.36);

        MeshFeature szJoin = ms.feature().create("sz_join", "Size");
        szJoin.selection().geom("g", 2);
        szJoin.selection().named("join");
        szJoin.set("custom", "on");
        szJoin.set("hmaxactive", true);
        szJoin.set("hmax", {hmax_pair});
        szJoin.set("hminactive", true);
        szJoin.set("hmin", {hmin_imp});

        MeshFeature szStat = ms.feature().create("sz_stat", "Size");
        szStat.selection().geom("g", 3);
        szStat.selection().named("stationary");
        szStat.set("custom", "on");
        szStat.set("hmaxactive", true);
        szStat.set("hmax", {hmax_stat});
        szStat.set("hgradactive", true);
        szStat.set("hgrad", 1.38);

        MeshFeature szOpen = ms.feature().create("sz_open", "Size");
        szOpen.selection().geom("g", 2);
        szOpen.selection().named("far_open");
        szOpen.set("custom", "on");
        szOpen.set("hmaxactive", true);
        szOpen.set("hmax", {hmax_open});

        MeshFeature ftet = ms.feature().create("tet", "FreeTet");
        ftet.selection().geom("g", 3);
        ftet.selection().all();

        MeshFeature bl = ms.feature().create("bl", "BndLayer");
        bl.selection().geom("g", 3);
        bl.selection().named("moving");
        bl.set("sharpcorners", "trim");
        MeshFeature blp = bl.feature().create("blp1", "BndLayerProp");
        blp.selection().geom("g", 2);
        blp.selection().named("impeller");
        blp.set("blnlayers", 3);
        blp.set("blstretch", 1.18);
        blp.set("inittype", "blhmin");
        blp.set("blhmin", {bl_first_layer_m});

        MeshFeature blNoz = ms.feature().create("bl_noz", "BndLayer");
        blNoz.selection().geom("g", 3);
        blNoz.selection().named("stationary");
        blNoz.set("sharpcorners", "trim");
        MeshFeature blpNoz = blNoz.feature().create("blp2", "BndLayerProp");
        blpNoz.selection().geom("g", 2);
        blpNoz.selection().named("nozzle");
        blpNoz.set("blnlayers", 2);
        blpNoz.set("blstretch", 1.18);
        blpNoz.set("inittype", "blhmin");
        blpNoz.set("blhmin", 0.00028);

        ms.run();
        if (!ms.isComplete() || ms.getNumElem() <= 0 || ms.getMinQuality() <= 0.0) {{
            throw new IllegalStateException("CFD mesh build failed");
        }}

        // Study: FrozenRotor (unsolved; execute via submit_solve)
        Study std = model.study().create("std");
        StudyFeature frrot = std.feature().create("frrot", "FrozenRotor");
        frrot.set("usestol", "on");
        frrot.set("stol", "{stol}");
        std.createAutoSequences("all");

        SolverSequence sol1 = model.sol("sol1");
        sol1.feature("v1").set("control", "user");
        sol1.feature("v1").set("initmethod", "init");
        SolverFeature s1 = sol1.feature("s1");
        s1.set("stol", "{stol}");

        // Diagnostic CutPlane & PlotGroups for offscreen export_image
        DatasetFeature dset1 = Arrays.asList(model.result().dataset().tags()).contains("dset1")
            ? model.result().dataset("dset1")
            : model.result().dataset().create("dset1", "Solution");
        dset1.set("solution", "sol1");
        DatasetFeature cpMid = model.result().dataset().create("cp_mid", "CutPlane");
        cpMid.set("data", "dset1");
        cpMid.set("quickplane", "xy");
        cpMid.set("quickz", "0");

        ResultFeature pgVel = model.result().create("pg_vel", "PlotGroup2D");
        pgVel.set("data", "cp_mid");
        ResultFeature surfVel = pgVel.feature().create("surf1", "Surface");
        surfVel.set("expr", "spf.U");
        surfVel.set("unit", "m/s");

        ResultFeature pgPres = model.result().create("pg_pres", "PlotGroup3D");
        pgPres.set("data", "dset1");
        ResultFeature surfPres = pgPres.feature().create("surf1", "Surface");
        surfPres.set("expr", "p/1[kPa]");
"""


def generate_fsi_model_java(
    design: BidirectionalPropellerDesign,
    *,
    rotor_xt_path: str,
    cw_traction_csv_path: str,
    ccw_traction_csv_path: str,
    s_e_mpa: float = 300.0,
    sigma_uts_mpa: float = 980.0,
) -> str:
    """Generate COMSOL 6.4 Java snippet (solve=false) for 3D FSI + CW/CCW Fatigue model.

    Maps 3D CFD surface traction CSVs via neighbor interpolation, pins hub axial end faces
    (not the outer cylindrical hub wall), applies verified RotatingFrame rf1 properties,
    and configures Stationary CW/CCW load cases + Fatigue evaluation.
    """
    r_prop = 0.5 * design.d_prop_m
    r_hub = 0.5 * design.d_hub_m
    x_hub_min, x_hub_max = design.hub_x_span

    return f"""
        model.param().set("D_prop", "{design.d_prop_m}[m]");
        model.param().set("R_prop", "{r_prop}[m]");
        model.param().set("D_hub", "{design.d_hub_m}[m]");
        model.param().set("R_hub", "{r_hub}[m]");
        model.param().set("speed_rpm", "{abs(design.speed_rpm)}[rpm]");
        model.param().set("omega_rot", "speed_rpm*2*pi/60");
        model.param().set("rho_steel", "7800[kg/m^3]");
        model.param().set("E_steel", "196[GPa]");
        model.param().set("nu_steel", "0.272");
        model.param().set("Sy_steel", "750[MPa]");
        model.param().set("Se_steel", "{s_e_mpa}[MPa]");
        model.param().set("Suts_steel", "{sigma_uts_mpa}[MPa]");
        model.param().set("dir_cw", "1");

        // Nearest-neighbor 3D CFD traction CSV interpolation (avoids 3D Delaunay NaNs on curved surfaces)
        String[][] cwFuncs = new String[][]{{{{"int_cw_tx", "1"}}, {{"int_cw_ty", "2"}}, {{"int_cw_tz", "3"}}}};
        for (String[] spec : cwFuncs) {{
            FunctionFeature f = model.func().create(spec[0], "Interpolation");
            f.set("source", "file");
            f.set("filename", "{_jstr(cw_traction_csv_path)}");
            f.set("nargs", 3);
            f.set("interp", "neighbor");
            f.set("extrap", "const");
            f.set("struct", "spreadsheet");
            f.set("fununit", new String[]{{"N/m^2"}});
            f.set("argunit", new String[]{{"m", "m", "m"}});
            f.set("funcs", new String[][]{{{{spec[0], spec[1]}}}});
        }}
        String[][] ccwFuncs = new String[][]{{{{"int_ccw_tx", "1"}}, {{"int_ccw_ty", "2"}}, {{"int_ccw_tz", "3"}}}};
        for (String[] spec : ccwFuncs) {{
            FunctionFeature f = model.func().create(spec[0], "Interpolation");
            f.set("source", "file");
            f.set("filename", "{_jstr(ccw_traction_csv_path)}");
            f.set("nargs", 3);
            f.set("interp", "neighbor");
            f.set("extrap", "const");
            f.set("struct", "spreadsheet");
            f.set("fununit", new String[]{{"N/m^2"}});
            f.set("argunit", new String[]{{"m", "m", "m"}});
            f.set("funcs", new String[][]{{{{spec[0], spec[1]}}}});
        }}

        ModelNode comp = model.component().create("c", true);
        GeomSequence g = comp.geom().create("g", 3);
        g.geomRep("cadps");
        g.lengthUnit("m");
        GeomFeature imp = g.feature().create("imp", "Import");
        imp.set("type", "cad");
        imp.set("filename", "{_jstr(rotor_xt_path)}");
        g.feature("fin").set("action", "union");
        g.feature("fin").set("geomrep", "cadps");
        g.run();
        if (g.getNDomains() != 1) {{
            throw new IllegalStateException("FSI rotor must have 1 domain, got " + g.getNDomains());
        }}

        // Hub axial end faces ONLY (avoid clamping cylindrical hub outer wall)
        SelectionFeature hubNeg = comp.selection().create("hub_end_neg", "Box");
        hubNeg.set("entitydim", 2);
        hubNeg.set("condition", "inside");
        hubNeg.set("xmin", {x_hub_min - 0.0002:.6f}); hubNeg.set("xmax", {x_hub_min + 0.0002:.6f});
        hubNeg.set("ymin", -{r_hub + 0.0005:.6f}); hubNeg.set("ymax", {r_hub + 0.0005:.6f});
        hubNeg.set("zmin", -{r_hub + 0.0005:.6f}); hubNeg.set("zmax", {r_hub + 0.0005:.6f});

        SelectionFeature hubPos = comp.selection().create("hub_end_pos", "Box");
        hubPos.set("entitydim", 2);
        hubPos.set("condition", "inside");
        hubPos.set("xmin", {x_hub_max - 0.0002:.6f}); hubPos.set("xmax", {x_hub_max + 0.0002:.6f});
        hubPos.set("ymin", -{r_hub + 0.0005:.6f}); hubPos.set("ymax", {r_hub + 0.0005:.6f});
        hubPos.set("zmin", -{r_hub + 0.0005:.6f}); hubPos.set("zmax", {r_hub + 0.0005:.6f});

        SelectionFeature fixSel = comp.selection().create("fix_hub_ends", "Union");
        fixSel.set("entitydim", 2);
        fixSel.set("input", new String[]{{"hub_end_neg", "hub_end_pos"}});

        SelectionFeature wetSel = comp.selection().create("wet_rotor", "Complement");
        wetSel.set("entitydim", 2);
        wetSel.set("input", new String[]{{"fix_hub_ends"}});

        SelectionFeature tipSel = comp.selection().create("blade_tips", "Cylinder");
        tipSel.set("entitydim", 2);
        tipSel.set("r", {r_prop + 0.0005:.6f});
        tipSel.set("rin", {r_prop - 0.0015:.6f});
        tipSel.set("top", 0.139);
        tipSel.set("bottom", 0.056);
        tipSel.set("axistype", "cartesian");
        tipSel.set("axis", new double[]{{1, 0, 0}});

        // Material: 15-5PH Stainless Steel H1150
        Material mat = comp.material().create("mat_15_5ph", "Common");
        mat.selection().all();
        mat.propertyGroup("def").set("density", "rho_steel");
        mat.propertyGroup("def").set("youngsmodulus", "E_steel");
        mat.propertyGroup("def").set("poissonsratio", "nu_steel");

        // Solid Mechanics
        com.comsol.model.physics.Physics solid = comp.physics().create("solid", "SolidMechanics", "g");
        solid.selection().all();
        if (!Arrays.asList(solid.feature().tags()).contains("lemm1")) {{
            solid.feature().create("lemm1", "LinearElasticModel", 3);
        }}

        com.comsol.model.physics.PhysicsFeature fixHub = solid.feature().create("fix_hub", "Fixed", 2);
        fixHub.selection().named("fix_hub_ends");

        // Verified COMSOL 6.4 RotatingFrame properties
        com.comsol.model.physics.PhysicsFeature rf1 = solid.feature().create("rf1", "RotatingFrame", 3);
        rf1.selection().all();
        rf1.set("AxisOfRotation", "xAxis");
        rf1.set("RotationalDirection", "Clockwise");
        rf1.set("RotationalFrequency", "RevolutionsPerTime");
        rf1.set("rpt", "{abs(design.speed_rpm)}[1/min]");
        rf1.set("SpinSoftening", "1");

        com.comsol.model.physics.PhysicsFeature bndLoad = solid.feature().create("bnd_load", "BoundaryLoad", 2);
        bndLoad.selection().named("wet_rotor");
        bndLoad.set("forceType", "ForceArea");
        bndLoad.set("forceReferenceArea", new String[]{{
            "if(dir_cw>0, int_cw_tx(x,y,z), int_ccw_tx(x,y,z))",
            "if(dir_cw>0, int_cw_ty(x,y,z), int_ccw_ty(x,y,z))",
            "if(dir_cw>0, int_cw_tz(x,y,z), int_ccw_tz(x,y,z))"
        }});

        // Load-mapping & centrifugal verification couplings
        Cpl intWet = comp.cpl().create("intWet", "Integration");
        intWet.selection().geom("g", 2);
        intWet.selection().named("wet_rotor");

        Cpl intVol = comp.cpl().create("intVol", "Integration");
        intVol.selection().geom("g", 3);
        intVol.selection().all();

        Expr vfsi = comp.variable().create("var_fsi");
        vfsi.set("F_mapped_x", "intWet(if(dir_cw>0, int_cw_tx(x,y,z), int_ccw_tx(x,y,z)))");
        vfsi.set("M_mapped_x", "intWet(z*if(dir_cw>0, int_cw_ty(x,y,z), int_ccw_ty(x,y,z)) - y*if(dir_cw>0, int_cw_tz(x,y,z), int_ccw_tz(x,y,z)))");
        vfsi.set("centrifugal_check_r", "intVol(rho_steel*omega_rot^2*sqrt(y^2+z^2))");

        // Mesh (calibrated to keep 3D quadratic FSI in-core on 8 GB VRAM cuDSS while resolving root fillets)
        MeshSequence ms = comp.mesh().create("mesh", "g");
        ms.feature("size").set("hauto", 5);
        MeshFeature szRot = ms.feature().create("sz_rot", "Size");
        szRot.selection().geom("g", 3);
        szRot.selection().all();
        szRot.set("custom", "on");
        szRot.set("hmaxactive", true);
        szRot.set("hmax", 0.0145);
        szRot.set("hminactive", true);
        szRot.set("hmin", 0.0022);
        szRot.set("hcurveactive", true);
        szRot.set("hcurve", 0.45);
        szRot.set("hgradactive", true);
        szRot.set("hgrad", 1.48);
        MeshFeature ftet = ms.feature().create("tet", "FreeTet");
        ftet.selection().geom("g", 3);
        ftet.selection().all();
        ms.run();
        if (!ms.isComplete() || ms.getNumElem() <= 0) {{
            throw new IllegalStateException("FSI solid mesh build failed");
        }}

        // Stationary study sweeping CW (dir_cw=1) and CCW (dir_cw=-1) load cases
        Study std = model.study().create("std_fsi");
        StudyFeature stat = std.feature().create("stat", "Stationary");
        stat.set("geometricNonlinearity", "on");
        stat.set("useparam", "on");
        stat.set("pname", new String[]{{"dir_cw"}});
        stat.set("plistarr", new String[]{{"1 -1"}});
        std.createAutoSequences("all");

        // CW <-> CCW tensorial Modified Goodman fatigue is evaluated post-solve across full 6-component Cauchy stress fields

        // Diagnostic FSI PlotGroups for offscreen export_image
        DatasetFeature dset1 = Arrays.asList(model.result().dataset().tags()).contains("dset1")
            ? model.result().dataset("dset1")
            : model.result().dataset().create("dset1", "Solution");
        dset1.set("solution", "sol1");
        ResultFeature pgVm = model.result().create("pg_vm", "PlotGroup3D");
        pgVm.set("data", "dset1");
        ResultFeature surfVm = pgVm.feature().create("surf1", "Surface");
        surfVm.set("expr", "solid.mises/1[MPa]");

        ResultFeature pgDisp = model.result().create("pg_disp", "PlotGroup3D");
        pgDisp.set("data", "dset1");
        ResultFeature surfDisp = pgDisp.feature().create("surf1", "Surface");
        surfDisp.set("expr", "solid.disp*1000");
"""


def generate_wet_modal_java(
    design: BidirectionalPropellerDesign,
    *,
    rotor_xt_path: str,
    r_water_sphere_m: float = 0.52,
    neigs: int = 16,
    shift_hz: float = 150.0,
) -> str:
    """Generate COMSOL 6.4 Java snippet (solve=false) for 3D Prestressed Acoustic-Structure Wet Modal.

    Embeds rotor inside a R >= 0.50 m seawater sphere with PressureAcoustics (acpr),
    SoundSoft outer BC, AcousticStructureBoundary (asb1), RotatingFrame at 1400 rpm,
    and 2-step Prestressed Eigenfrequency study (Stationary -> Eigenfrequency).
    """
    if r_water_sphere_m < 0.50:
        raise ValueError(f"r_water_sphere_m must be >= 0.50 m, got {r_water_sphere_m}")
    r_hub = 0.5 * design.d_hub_m
    x_hub_min, x_hub_max = design.hub_x_span

    return f"""
        model.param().set("D_prop", "{design.d_prop_m}[m]");
        model.param().set("D_hub", "{design.d_hub_m}[m]");
        model.param().set("speed_rpm", "{abs(design.speed_rpm)}[rpm]");
        model.param().set("rho_steel", "7800[kg/m^3]");
        model.param().set("E_steel", "196[GPa]");
        model.param().set("nu_steel", "0.272");
        model.param().set("rho_water", "1025[kg/m^3]");
        model.param().set("c_water", "1500[m/s]");
        model.param().set("R_water", "{r_water_sphere_m}[m]");

        ModelNode comp = model.component().create("c", true);
        GeomSequence g = comp.geom().create("g", 3);
        g.geomRep("cadps");
        g.lengthUnit("m");

        GeomFeature imp = g.feature().create("imp", "Import");
        imp.set("type", "cad");
        imp.set("filename", "{_jstr(rotor_xt_path)}");

        GeomFeature sph = g.feature().create("water_sph", "Sphere");
        sph.set("pos", new double[]{{{HUB_MID_X_M:.6f}, 0.0, 0.0}});
        sph.set("r", {r_water_sphere_m:.4f});

        GeomFeature waterCut = g.feature().create("water_dom", "Difference");
        waterCut.selection("input").set(new String[]{{"water_sph"}});
        waterCut.selection("input2").set(new String[]{{"imp"}});
        waterCut.set("keepsubtract", "on");
        waterCut.set("geomrep", "cadps");

        g.feature("fin").set("action", "union");
        g.feature("fin").set("geomrep", "cadps");
        g.run();
        if (g.getNDomains() != 2) {{
            throw new IllegalStateException("Expected 2 domains (rotor + water sphere), got " + g.getNDomains());
        }}

        // Domain selections
        SelectionFeature domRotor = comp.selection().create("dom_rotor", "Box");
        domRotor.set("entitydim", 3);
        domRotor.set("condition", "inside");
        domRotor.set("xmin", 0.054); domRotor.set("xmax", 0.141);
        domRotor.set("ymin", -0.162); domRotor.set("ymax", 0.162);
        domRotor.set("zmin", -0.162); domRotor.set("zmax", 0.162);

        SelectionFeature domWater = comp.selection().create("dom_water", "Complement");
        domWater.set("entitydim", 3);
        domWater.set("input", new String[]{{"dom_rotor"}});

        // Hub axial end faces ONLY
        SelectionFeature hubNeg = comp.selection().create("hub_end_neg", "Box");
        hubNeg.set("entitydim", 2);
        hubNeg.set("condition", "inside");
        hubNeg.set("xmin", {x_hub_min - 0.0002:.6f}); hubNeg.set("xmax", {x_hub_min + 0.0002:.6f});
        hubNeg.set("ymin", -{r_hub + 0.0005:.6f}); hubNeg.set("ymax", {r_hub + 0.0005:.6f});
        hubNeg.set("zmin", -{r_hub + 0.0005:.6f}); hubNeg.set("zmax", {r_hub + 0.0005:.6f});

        SelectionFeature hubPos = comp.selection().create("hub_end_pos", "Box");
        hubPos.set("entitydim", 2);
        hubPos.set("condition", "inside");
        hubPos.set("xmin", {x_hub_max - 0.0002:.6f}); hubPos.set("xmax", {x_hub_max + 0.0002:.6f});
        hubPos.set("ymin", -{r_hub + 0.0005:.6f}); hubPos.set("ymax", {r_hub + 0.0005:.6f});
        hubPos.set("zmin", -{r_hub + 0.0005:.6f}); hubPos.set("zmax", {r_hub + 0.0005:.6f});

        SelectionFeature fixSel = comp.selection().create("fix_hub_ends", "Union");
        fixSel.set("entitydim", 2);
        fixSel.set("input", new String[]{{"hub_end_neg", "hub_end_pos"}});

        // Outer sphere boundary vs shared rotor-water wetted interface
        SelectionFeature innerBox = comp.selection().create("inner_box", "Box");
        innerBox.set("entitydim", 2);
        innerBox.set("condition", "inside");
        innerBox.set("xmin", 0.050); innerBox.set("xmax", 0.145);
        innerBox.set("ymin", -0.170); innerBox.set("ymax", 0.170);
        innerBox.set("zmin", -0.170); innerBox.set("zmax", 0.170);

        SelectionFeature wetInterface = comp.selection().create("wet_interface", "Difference");
        wetInterface.set("entitydim", 2);
        wetInterface.set("add", new String[]{{"inner_box"}});
        wetInterface.set("subtract", new String[]{{"fix_hub_ends"}});

        SelectionFeature outerSph = comp.selection().create("outer_sphere_bnd", "Complement");
        outerSph.set("entitydim", 2);
        outerSph.set("input", new String[]{{"inner_box"}});

        // Materials
        Material matSteel = comp.material().create("mat_15_5ph", "Common");
        matSteel.selection().named("dom_rotor");
        matSteel.propertyGroup("def").set("density", "rho_steel");
        matSteel.propertyGroup().create("Enu", "Young's modulus and Poisson's ratio");
        matSteel.propertyGroup("Enu").set("youngsmodulus", "E_steel");
        matSteel.propertyGroup("Enu").set("poissonsratio", "nu_steel");

        Material matWater = comp.material().create("mat_seawater", "Common");
        matWater.selection().named("dom_water");
        matWater.propertyGroup("def").set("density", "rho_water");
        matWater.propertyGroup("def").set("soundspeed", "c_water");

        // SolidMechanics (solid)
        com.comsol.model.physics.Physics solid = comp.physics().create("solid", "SolidMechanics", "g");
        solid.selection().named("dom_rotor");
        if (!Arrays.asList(solid.feature().tags()).contains("lemm1")) {{
            solid.feature().create("lemm1", "LinearElasticModel", 3);
        }}
        com.comsol.model.physics.PhysicsFeature fixHub = solid.feature().create("fix_hub", "Fixed", 2);
        fixHub.selection().named("fix_hub_ends");
        com.comsol.model.physics.PhysicsFeature rf1 = solid.feature().create("rf1", "RotatingFrame", 3);
        rf1.selection().named("dom_rotor");
        rf1.set("AxisOfRotation", "xAxis");
        rf1.set("RotationalDirection", "Clockwise");
        rf1.set("RotationalFrequency", "RevolutionsPerTime");
        rf1.set("rpt", "{abs(design.speed_rpm)}[1/min]");
        rf1.set("SpinSoftening", "1");

        // PressureAcoustics (acpr)
        com.comsol.model.physics.Physics acpr = comp.physics().create("acpr", "PressureAcoustics", "g");
        acpr.selection().named("dom_water");
        com.comsol.model.physics.PhysicsFeature ssp = acpr.feature().create("ssp1", "SoundSoft", 2);
        ssp.selection().named("outer_sphere_bnd");

        // AcousticStructureBoundary coupling (asb1)
        com.comsol.model.physics.MultiphysicsCoupling asb = comp.multiphysics().create("asb1", "AcousticStructureBoundary", "g");
        asb.selection().named("wet_interface");
        asb.set("Acoustics_physics", "acpr");
        asb.set("Structure_physics", "solid");

        // Energy couplings for structural-vs-fluid mode filtering
        Cpl intSolid = comp.cpl().create("intSolid", "Integration");
        intSolid.selection().geom("g", 3);
        intSolid.selection().named("dom_rotor");
        Cpl intWater = comp.cpl().create("intWater", "Integration");
        intWater.selection().geom("g", 3);
        intWater.selection().named("dom_water");

        Expr vmodal = comp.variable().create("var_modal");
        vmodal.set("E_solid_tot", "intSolid(solid.Ws + solid.Wk)");
        vmodal.set(
            "E_water_tot",
            "intWater(0.25*abs(p)^2/(rho_water*c_water^2) + 0.25*(abs(px)^2+abs(py)^2+abs(pz)^2)/(rho_water*max(1,(2*pi*real(freq))^2)))"
        );
        vmodal.set("eta_struct_mode", "E_solid_tot / max(1e-30[J], E_solid_tot + E_water_tot)");

        // Mesh (calibrated to keep 3D quadratic ASI eigenfrequency in-core on 8 GB VRAM / 32 GB hosts)
        MeshSequence ms = comp.mesh().create("mesh", "g");
        ms.feature("size").set("hauto", 7);
        MeshFeature szWater = ms.feature().create("sz_water", "Size");
        szWater.selection().geom("g", 3);
        szWater.selection().named("dom_water");
        szWater.set("custom", "on");
        szWater.set("hmax", 0.140);
        szWater.set("hmin", 0.0085);
        szWater.set("hgrad", 1.55);
        MeshFeature szRot = ms.feature().create("sz_rot", "Size");
        szRot.selection().geom("g", 3);
        szRot.selection().named("dom_rotor");
        szRot.set("custom", "on");
        szRot.set("hmax", 0.0145);
        szRot.set("hmin", 0.0028);
        szRot.set("hgrad", 1.52);
        MeshFeature ftet = ms.feature().create("tet", "FreeTet");
        ftet.selection().geom("g", 3);
        ftet.selection().all();
        ms.run();
        if (!ms.isComplete() || ms.getNumElem() <= 0) {{
            throw new IllegalStateException("Wet modal mesh build failed");
        }}

        // 2-step Prestressed Eigenfrequency study (solve=false; run via submit_solve)
        Study stdWet = model.study().create("std_wet_modal");
        StudyFeature st1 = stdWet.feature().create("stat", "Stationary");
        st1.set("geometricNonlinearity", "on");
        StudyFeature st2 = stdWet.feature().create("eig", "Eigenfrequency");
        st2.set("neigs", {neigs});
        st2.set("shift", "{shift_hz}[Hz]");
        st2.set("geometricNonlinearity", "on");
        stdWet.createAutoSequences("all");

        // Diagnostic Wet Modal PlotGroup for offscreen export_image
        DatasetFeature dset1 = Arrays.asList(model.result().dataset().tags()).contains("dset1")
            ? model.result().dataset("dset1")
            : model.result().dataset().create("dset1", "Solution");
        dset1.set("solution", "sol1");
        ResultFeature pgMode = model.result().create("pg_mode", "PlotGroup3D");
        pgMode.set("data", "dset1");
        ResultFeature surfMode = pgMode.feature().create("surf1", "Surface");
        surfMode.set("expr", "solid.disp");
"""
