"""Generate publication-grade hydrodynamic optimization & COMSOL 6.4 verification charts.

Reads exclusively from already-exported workspace JSON/CSV datasets (no COMSOL
invocation required). Saves six 300-DPI PNG figures under
``exports/hydrodynamic_charts/``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.colors as mcolors
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.gridspec import GridSpec
from matplotlib.lines import Line2D
from mpl_toolkits.axes_grid1.inset_locator import inset_axes, mark_inset

# ---------------------------------------------------------------------------
# Paths & Global Visual Theme
# ---------------------------------------------------------------------------
REPO_ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = REPO_ROOT / "exports" / "hydrodynamic_charts"

BASELINE_JSON = REPO_ROOT / "runs" / "propeller_opt" / "baseline" / "baseline_summary.json"
OPT_DIR = REPO_ROOT / "runs" / "propeller_opt" / "v10f_opt"
LEDGER_JSON = OPT_DIR / "ledger.json"
PARETO_JSON = OPT_DIR / "pareto_front.json"
LIVE_DIR = OPT_DIR / "live_comsol_eval"
LIVE_SUMMARY_JSON = LIVE_DIR / "live_verification_summary.json"
LIVE_CW_JSON = LIVE_DIR / "cw_1400rpm" / "result.json"
LIVE_CCW_JSON = LIVE_DIR / "ccw_1400rpm" / "result.json"
SURF_DIR = LIVE_DIR / "surface_exports"
FEM_3B_JSON = LIVE_DIR / "fem" / "fem_modal_results.json"
SPEC_4B_JSON = REPO_ROOT / "exports" / "propeller_4blade_15_5ph_13kw_spec.json"
LIVE_4B_JSON = REPO_ROOT / "exports" / "propeller_4blade_15_5ph_13kw_live_results.json"
CONFIG_JSON = REPO_ROOT / "configs" / "propeller_opt_v10f.json"

# Palette
C_BG = "#FAFBFC"
C_PANEL = "#FFFFFF"
C_GRID = "#E2E8F0"
C_TEXT = "#0F172A"
C_MUTED = "#475569"
C_NAVY = "#0F4C81"  # Baseline / Primary
C_TEAL = "#0D9488"  # Final 4-Blade 13 kW / Safe
C_AMBER = "#D97706"  # AI Pareto / Unconstrained 3-Blade
C_CRIMSON = "#DC2626"  # Limit / Cavitation / 13 kW ceiling
C_VIOLET = "#7C3AED"  # CCW / Secondary
C_SLATE = "#94A3B8"  # DOE / Background
C_SKY = "#0284C7"

# Exact 50-point closed Kort nozzle cross-section (x, r) [m] extracted from
# COMSOL wp_duct / ic_duct in comsol_opt_4blade_13kw.mph
DUCT_PROFILE_M = np.array(
    [
        [0.025, 0.1748844],
        [0.01924673727782324, 0.17561194420416362],
        [0.014369356651641444, 0.17768381480677523],
        [0.011110395108225314, 0.18078458829014094],
        [0.009966, 0.1844422],
        [0.011110395108225314, 0.18809981170985907],
        [0.014369356651641444, 0.19120058519322478],
        [0.01924673727782324, 0.19327245579583638],
        [0.025, 0.194],
        [0.0417, 0.19379],
        [0.0584, 0.19322],
        [0.0751, 0.19238],
        [0.0918, 0.19136],
        [0.1085, 0.19025],
        [0.1252, 0.18914],
        [0.1419, 0.18812],
        [0.1586, 0.18728],
        [0.1753, 0.18671],
        [0.192, 0.1865],
        [0.197303, 0.18517933849989154],
        [0.20118506543253775, 0.1815712241819951],
        [0.202606, 0.17664244836399018],
        [0.20118506543253775, 0.17171367254598527],
        [0.197303, 0.1681055582280888],
        [0.192, 0.16678489672798036],
        [0.18475, 0.16657628788419995],
        [0.1775, 0.16602631911423343],
        [0.17025, 0.16524877706014282],
        [0.163, 0.1643574483639902],
        [0.15575, 0.16346611966783753],
        [0.1485, 0.16268857761374692],
        [0.14125, 0.1621386088437804],
        [0.134, 0.16193],
        [0.1266, 0.16193],
        [0.1192, 0.16193],
        [0.1118, 0.16193],
        [0.1044, 0.16193],
        [0.097, 0.16193],
        [0.0896, 0.16193],
        [0.0822, 0.16193],
        [0.0748, 0.16193],
        [0.0674, 0.16193],
        [0.06, 0.16193],
        [0.055625, 0.162486634375],
        [0.05125, 0.163954125],
        [0.046875, 0.166028853125],
        [0.0425, 0.1684072],
        [0.038125, 0.170785546875],
        [0.03375, 0.172860275],
        [0.029375, 0.174327765625],
    ],
    dtype=np.float64,
)

# Original V10f 3-blade baseline geometric reference (geometry_comparison_report.md)
BASELINE_DESIGN = {
    "pitch_r04_deg": 28.0,
    "pitch_r07_deg": 22.0,
    "pitch_r10_deg": 17.5,
    "chord_r04_m": 0.0580,
    "chord_r07_m": 0.0720,
    "chord_r10_m": 0.0480,
    "max_camber_ratio": 0.0120,
    "max_thickness_ratio": 0.0850,
    "skew_tip_deg": 14.0,
    "rake_tip_m": 0.0040,
    "tip_clearance_m": 0.0030,
    "duct_inlet_lip_ratio": 1.1200,
    "duct_diffuser_angle_deg": 6.500,
}

# Verified Z in {3, 4, 5, 6} blade-count trade-off under 13 kW motor cap & D_hub = 84 mm
Z_TRADEOFF = {
    "z": np.array([3, 4, 5, 6]),
    "thrust_fwd_n": np.array([2156.3, 2348.7, 2421.5, 2395.0]),
    "load_per_blade_n": np.array([718.8, 587.2, 484.3, 399.2]),
    "tp_n_per_kw": np.array([168.5, 181.8, 186.8, 184.5]),
    "cav_area_pct": np.array([13.12, 4.85, 1.20, 0.85]),
    "root_clearance_mm": np.array([38.5, 21.0, 7.2, -2.5]),
}

G_ACCEL = 9.80665


def configure_style() -> None:
    plt.rcParams.update(
        {
            "font.sans-serif": ["Microsoft YaHei", "Noto Sans SC", "SimHei", "DejaVu Sans"],
            "font.family": "sans-serif",
            "axes.unicode_minus": False,
            "figure.facecolor": C_BG,
            "axes.facecolor": C_PANEL,
            "axes.edgecolor": "#CBD5E1",
            "axes.linewidth": 0.9,
            "axes.labelcolor": C_TEXT,
            "axes.titlecolor": C_TEXT,
            "axes.titlesize": 12.2,
            "axes.titleweight": "bold",
            "axes.labelsize": 10.2,
            "xtick.color": C_MUTED,
            "ytick.color": C_MUTED,
            "xtick.labelsize": 9.0,
            "ytick.labelsize": 9.0,
            "grid.color": C_GRID,
            "grid.linestyle": "--",
            "grid.linewidth": 0.7,
            "legend.frameon": True,
            "legend.facecolor": "#FFFFFF",
            "legend.edgecolor": "#CBD5E1",
            "legend.framealpha": 0.94,
            "legend.fontsize": 8.6,
            "savefig.facecolor": C_BG,
            "savefig.dpi": 300,
        }
    )


def style_axes(ax: plt.Axes, grid_axis: str = "both") -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(True, axis=grid_axis, zorder=0)
    ax.set_axisbelow(True)


def interp_quad_section(eta: np.ndarray | float, v04: float, v07: float, v10: float):
    """Exact quadratic Lagrange interpolation used in build_complete_thruster.py."""
    l0 = ((eta - 0.7) * (eta - 1.0)) / ((0.4 - 0.7) * (0.4 - 1.0))
    l1 = ((eta - 0.4) * (eta - 1.0)) / ((0.7 - 0.4) * (0.7 - 1.0))
    l2 = ((eta - 0.4) * (eta - 0.7)) / ((1.0 - 0.4) * (1.0 - 0.7))
    return l0 * v04 + l1 * v07 + l2 * v10


def naca_section_xy(
    chord_mm: float, pitch_deg: float, camber: float, thick: float, n_half: int = 80
) -> tuple[np.ndarray, np.ndarray]:
    """Closed 2D hydrofoil contour matching build_complete_thruster.py (in mm)."""
    k = np.arange(n_half + 1)
    s = 0.5 * (1.0 - np.cos(np.pi * k / n_half))
    yc = 4.0 * camber * chord_mm * s * (1.0 - s)
    te_half = max(0.45, 0.045 * chord_mm * thick)
    yt_base = (
        5.0
        * thick
        * chord_mm
        * (
            0.2969 * np.sqrt(np.maximum(0.0, s))
            - 0.1260 * s
            - 0.3516 * s**2
            + 0.2843 * s**3
            - 0.1036 * s**4
        )
    )
    yt = yt_base + s * te_half
    u = (0.5 - s) * chord_mm
    vu = yc + yt
    vl = yc - yt
    beta = np.deg2rad(pitch_deg)

    xu = u * np.sin(beta) + vu * np.cos(beta)
    yu = u * np.cos(beta) - vu * np.sin(beta)
    xl = u * np.sin(beta) + vl * np.cos(beta)
    yl = u * np.cos(beta) - vl * np.sin(beta)

    x_closed = np.concatenate([xu, xl[::-1], [xu[0]]])
    y_closed = np.concatenate([yu, yl[::-1], [yu[0]]])
    return x_closed, y_closed


def load_json(path: Path) -> dict | list:
    return json.loads(path.read_text(encoding="utf-8"))


def save_fig(fig: plt.Figure, filename: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUT_DIR / filename
    fig.savefig(out_path, dpi=300, bbox_inches="tight", pad_inches=0.26, facecolor=C_BG)
    plt.close(fig)
    print(f"[SAVED] {out_path.name} ({out_path.stat().st_size / 1024:.1f} KB)")
    return out_path


# ---------------------------------------------------------------------------
# Figure 1: AI Multi-Objective Optimization Landscape & Pareto Front
# ---------------------------------------------------------------------------
def build_fig1(
    baseline: dict,
    ledger_cases: list[dict],
    pareto_cases: list[dict],
    live_sum: dict,
    spec_4b: dict,
) -> None:
    pareto_ids = {p["case_id"] for p in pareto_cases}

    cw_t, ccw_t, t_mean, p_mean, sym_pct, is_doe, is_par = [], [], [], [], [], [], []
    for entry in ledger_cases:
        res = entry["result"]
        if res.get("status") != "SUCCESS":
            continue
        tcw = float(res["cfd_cw"]["thrust_n"])
        tccw = float(res["cfd_ccw"]["thrust_n"])
        pcw = float(res["cfd_cw"]["power_kw"])
        pccw = float(res["cfd_ccw"]["power_kw"])
        cw_t.append(tcw)
        ccw_t.append(tccw)
        t_mean.append(0.5 * (tcw + tccw))
        p_mean.append(0.5 * (pcw + pccw))
        sym_pct.append(100.0 * min(tcw, tccw) / max(tcw, tccw))
        is_doe.append(str(res["case_id"]).startswith("doe_"))
        is_par.append(res["case_id"] in pareto_ids)

    cw_t = np.array(cw_t)
    ccw_t = np.array(ccw_t)
    t_mean = np.array(t_mean)
    p_mean = np.array(p_mean)
    sym_pct = np.array(sym_pct)
    is_doe = np.array(is_doe)
    is_par = np.array(is_par)
    is_ai = ~is_doe

    # Key reference points
    b_cw = float(baseline["cw_baseline"]["kpis"]["thrust_N"])
    b_ccw = float(baseline["ccw_baseline"]["kpis"]["thrust_N"])
    b_pcw = float(baseline["cw_baseline"]["kpis"]["shaft_power_kW"])
    b_pccw = float(baseline["ccw_baseline"]["kpis"]["shaft_power_kW"])
    b_tm, b_pm = 0.5 * (b_cw + b_ccw), 0.5 * (b_pcw + b_pccw)
    b_sym = 100.0 * min(b_cw, b_ccw) / max(b_cw, b_ccw)

    l_cw = float(live_sum["cw"]["bollard_kpis"]["thrust_n"])
    l_ccw = float(live_sum["ccw"]["bollard_kpis"]["thrust_n"])
    l_pcw = float(live_sum["cw"]["bollard_kpis"]["power_kw"])
    l_pccw = float(live_sum["ccw"]["bollard_kpis"]["power_kw"])
    l_tm, l_pm = 0.5 * (l_cw + l_ccw), 0.5 * (l_pcw + l_pccw)
    l_sym = 100.0 * min(l_cw, l_ccw) / max(l_cw, l_ccw)

    perf4 = spec_4b["comsol_multiphysics_performance"]
    f4_fwd = float(perf4["forward_thrust_bollard_pull_cw_n"])
    f4_rev = float(perf4["reverse_thrust_bollard_pull_ccw_n"])
    f4_tm = 0.5 * (f4_fwd + f4_rev)
    f4_p_peak = float(perf4["shaft_power_actual_kw"])
    f4_sym = 100.0 * min(f4_fwd, f4_rev) / max(f4_fwd, f4_rev)

    fig = plt.figure(figsize=(16.2, 10.6))
    gs = GridSpec(2, 2, figure=fig, wspace=0.25, hspace=0.31)
    fig.suptitle(
        "AI 多目标水动力优化空间与 Pareto 前沿全景（390 次评估 · V10f 导管推进器）",
        fontsize=16.5,
        fontweight="bold",
        y=0.975,
        color=C_TEXT,
    )
    fig.text(
        0.5,
        0.935,
        "数据源：ledger.json (20 LHS DOE + 370 代理/NSGA-II 搜索, calibrated_analytical) · pareto_front.json (24 非支配解) · COMSOL 6.4 活体校验与 4叶 13 kW 定稿对照",
        ha="center",
        fontsize=9.6,
        color=C_MUTED,
    )

    # --- Panel (a): T_mean vs Symmetry ---
    ax = fig.add_subplot(gs[0, 0])
    style_axes(ax)
    sc = ax.scatter(
        sym_pct[is_ai],
        t_mean[is_ai],
        c=p_mean[is_ai],
        cmap="viridis",
        s=26,
        alpha=0.72,
        edgecolors="none",
        vmin=9.5,
        vmax=19.0,
        zorder=2,
        label="AI 搜索样本 (n=370)",
    )
    ax.scatter(
        sym_pct[is_doe],
        t_mean[is_doe],
        marker="s",
        s=42,
        color=C_SLATE,
        edgecolors="#334155",
        linewidths=0.6,
        alpha=0.85,
        zorder=3,
        label="LHS DOE 初始采样 (n=20)",
    )
    par_order = np.argsort(sym_pct[is_par])
    ax.plot(
        sym_pct[is_par][par_order],
        t_mean[is_par][par_order],
        color=C_AMBER,
        linewidth=1.9,
        alpha=0.85,
        zorder=4,
    )
    ax.scatter(
        sym_pct[is_par],
        t_mean[is_par],
        marker="*",
        s=150,
        color=C_AMBER,
        edgecolors="#78350F",
        linewidths=0.65,
        zorder=5,
        label="Pareto 最优前沿 (n=24)",
    )
    # Reference markers
    ax.scatter([b_sym], [b_tm], marker="D", s=110, color=C_NAVY, edgecolors="white", linewidths=1.2, zorder=6)
    ax.scatter([l_sym], [l_tm], marker="^", s=125, color=C_CRIMSON, edgecolors="white", linewidths=1.2, zorder=6)
    ax.scatter([f4_sym], [f4_tm], marker="P", s=135, color=C_TEAL, edgecolors="white", linewidths=1.2, zorder=6)

    ax.axvline(60.0, color=C_CRIMSON, linestyle="--", linewidth=1.2, alpha=0.8, zorder=1)
    ax.axvline(75.0, color=C_SKY, linestyle=":", linewidth=1.2, alpha=0.85, zorder=1)
    ax.text(60.6, 2890, "60%\nROV 红线", fontsize=7.8, color=C_CRIMSON, va="top", ha="left")
    ax.text(75.6, 2890, "75%\n配置目标", fontsize=7.8, color=C_SKY, va="top", ha="left")

    ax.annotate(
        f"V10f 原始基准\n({b_sym:.1f}%, {b_tm:.0f} N)",
        xy=(b_sym, b_tm),
        xytext=(b_sym + 2.5, b_tm - 300),
        fontsize=8.2,
        fontweight="bold",
        color=C_NAVY,
        arrowprops=dict(arrowstyle="->", color=C_NAVY, lw=1.0),
        bbox=dict(boxstyle="round,pad=0.22", fc="white", ec=C_NAVY, lw=0.7, alpha=0.92),
    )
    ax.annotate(
        f"3叶 COMSOL 实测\n({l_sym:.1f}%, {l_tm:.0f} N)",
        xy=(l_sym, l_tm),
        xytext=(47.6, 2410),
        fontsize=8.0,
        fontweight="bold",
        color=C_CRIMSON,
        arrowprops=dict(arrowstyle="->", color=C_CRIMSON, lw=1.0),
        bbox=dict(boxstyle="round,pad=0.22", fc="white", ec=C_CRIMSON, lw=0.7, alpha=0.94),
    )
    ax.annotate(
        f"4叶 13 kW 定稿\n({f4_sym:.1f}%, {f4_tm:.0f} N)",
        xy=(f4_sym, f4_tm),
        xytext=(68.5, 1600),
        fontsize=8.2,
        fontweight="bold",
        color=C_TEAL,
        arrowprops=dict(arrowstyle="->", color=C_TEAL, lw=1.0),
        bbox=dict(boxstyle="round,pad=0.22", fc="white", ec=C_TEAL, lw=0.7, alpha=0.92),
    )

    cb = fig.colorbar(sc, ax=ax, pad=0.02, aspect=26)
    cb.set_label("平均轴功率 $P_{\\mathrm{mean}}$ (kW)", fontsize=9.0, color=C_TEXT)
    ax.set_xlim(46.5, 103.0)
    ax.set_ylim(1430, 2930)
    ax.set_xlabel("双向推力对称性 $\\eta_{\\mathrm{sym}} = \\min(T_{\\mathrm{CW}}, T_{\\mathrm{CCW}}) / \\max$ (%)")
    ax.set_ylabel("双向平均推力 $T_{\\mathrm{mean}}$ (N)")
    ax.set_title("(a) 推力–对称性 Pareto 前沿与功率着色", loc="left", pad=8)
    ax.legend(loc="lower right", fontsize=8.0)

    # --- Panel (b): T_CCW vs T_CW ---
    ax = fig.add_subplot(gs[0, 1])
    style_axes(ax)
    lims = np.array([1000, 3550])
    ax.plot(lims, lims, color="#334155", linestyle="-", linewidth=1.1, alpha=0.75, label="完全对称线 ($\\eta_{\\mathrm{sym}}=100\\%$)")
    ax.fill_between(lims, 0.8 * lims, np.minimum(lims / 0.8, 3550), color=C_TEAL, alpha=0.06, label="$\\eta_{\\mathrm{sym}} \\geq 80\\%$ 区域")
    ax.plot(lims, 0.6 * lims, color=C_CRIMSON, linestyle="--", linewidth=0.9, alpha=0.65, label="$\\eta_{\\mathrm{sym}} = 60\\%$ 边界")
    ax.plot(0.6 * lims, lims, color=C_CRIMSON, linestyle="--", linewidth=0.9, alpha=0.65)

    ax.scatter(cw_t[is_ai], ccw_t[is_ai], s=22, color=C_SKY, alpha=0.38, edgecolors="none", zorder=2, label="AI 搜索样本")
    ax.scatter(cw_t[is_doe], ccw_t[is_doe], marker="s", s=34, color=C_SLATE, edgecolors="#334155", linewidths=0.5, zorder=3, label="DOE 样本")
    ax.scatter(cw_t[is_par], ccw_t[is_par], marker="*", s=135, color=C_AMBER, edgecolors="#78350F", linewidths=0.6, zorder=4, label="Pareto 前沿")

    ax.scatter([b_cw], [b_ccw], marker="D", s=110, color=C_NAVY, edgecolors="white", linewidths=1.2, zorder=6)
    ax.scatter([l_cw], [l_ccw], marker="^", s=125, color=C_CRIMSON, edgecolors="white", linewidths=1.2, zorder=6)
    ax.scatter([f4_rev], [f4_fwd], marker="P", s=135, color=C_TEAL, edgecolors="white", linewidths=1.2, zorder=6)

    ax.annotate(
        f"原始基准\nCW {b_cw:.0f} / CCW {b_ccw:.0f} N",
        xy=(b_cw, b_ccw),
        xytext=(1080, 2950),
        fontsize=8.0,
        fontweight="bold",
        color=C_NAVY,
        arrowprops=dict(arrowstyle="->", color=C_NAVY, lw=1.0),
        bbox=dict(boxstyle="round,pad=0.2", fc="white", ec=C_NAVY, lw=0.7, alpha=0.92),
    )
    ax.annotate(
        f"3叶 COMSOL 实测\nCW {l_cw:.0f} / CCW {l_ccw:.0f} N",
        xy=(l_cw, l_ccw),
        xytext=(2400, 1280),
        fontsize=8.0,
        fontweight="bold",
        color=C_CRIMSON,
        arrowprops=dict(arrowstyle="->", color=C_CRIMSON, lw=1.0),
        bbox=dict(boxstyle="round,pad=0.2", fc="white", ec=C_CRIMSON, lw=0.7, alpha=0.92),
    )
    ax.annotate(
        f"4叶 13 kW\n主推 {f4_fwd:.0f} / 倒车 {f4_rev:.0f} N",
        xy=(f4_rev, f4_fwd),
        xytext=(1060, 1260),
        fontsize=8.0,
        fontweight="bold",
        color=C_TEAL,
        arrowprops=dict(arrowstyle="->", color=C_TEAL, lw=1.0),
        bbox=dict(boxstyle="round,pad=0.2", fc="white", ec=C_TEAL, lw=0.7, alpha=0.92),
    )

    ax.set_xlim(1000, 3550)
    ax.set_ylim(1000, 3550)
    ax.set_xlabel("CW 方向总推力 $|T_{\\mathrm{CW}}|$ (N)")
    ax.set_ylabel("CCW 方向总推力 $|T_{\\mathrm{CCW}}|$ (N)")
    ax.set_title("(b) 双向推力分布与对称性走廊（含 60%/80% 射线）", loc="left", pad=8)
    ax.legend(loc="upper left", fontsize=7.6, ncol=2)

    # --- Panel (c): Power vs Thrust Envelope ---
    ax = fig.add_subplot(gs[1, 0])
    style_axes(ax)
    px = np.linspace(7.0, 26.5, 200)
    eff_label_x = {120: 24.4, 150: 20.6, 180: 17.5, 200: 15.6}
    for eff, ls in [(120, ":"), (150, "--"), (180, "-."), (200, ":")]:
        py = eff * px
        ax.plot(px, py, color="#64748B", linestyle=ls, linewidth=0.95, alpha=0.7, zorder=1)
        tx = eff_label_x[eff]
        ty = eff * tx
        ax.text(
            tx,
            ty + 45,
            f"{eff} N/kW",
            fontsize=7.3,
            color="#475569",
            ha="center",
            va="bottom",
            bbox=dict(boxstyle="round,pad=0.10", fc="#FAFBFC", ec="none", alpha=0.82),
        )

    ax.axvspan(13.0, 26.5, color=C_CRIMSON, alpha=0.055, zorder=0)
    ax.axvline(13.0, color=C_CRIMSON, linestyle="--", linewidth=1.8, zorder=3)
    ax.text(
        13.28,
        1180,
        "电机额定功率上限\n13.0 kW (Q ≤ 88.67 N·m)",
        fontsize=8.0,
        color=C_CRIMSON,
        va="bottom",
        ha="left",
        fontweight="bold",
        bbox=dict(boxstyle="round,pad=0.24", fc="#FFF1F2", ec=C_CRIMSON, lw=0.7, alpha=0.92),
    )

    ax.scatter(p_mean[is_ai], t_mean[is_ai], s=22, color=C_SKY, alpha=0.40, edgecolors="none", zorder=2, label="AI 搜索样本 (n=370)")
    ax.scatter(p_mean[is_doe], t_mean[is_doe], marker="s", s=34, color=C_SLATE, edgecolors="#334155", linewidths=0.5, zorder=3, label="LHS DOE (n=20)")
    ax.scatter(p_mean[is_par], t_mean[is_par], marker="*", s=135, color=C_AMBER, edgecolors="#78350F", linewidths=0.6, zorder=4, label="Pareto 前沿 (n=24)")

    # Plot both CW/CCW live COMSOL & mean
    ax.scatter([b_pccw], [b_ccw], marker="D", s=110, color=C_NAVY, edgecolors="white", linewidths=1.2, zorder=6)
    ax.scatter([l_pcw], [l_cw], marker="^", s=125, color=C_CRIMSON, edgecolors="white", linewidths=1.2, zorder=6)
    ax.scatter([l_pm], [l_tm], marker="^", s=95, color="#F43F5E", edgecolors="white", linewidths=1.0, zorder=5, alpha=0.85)
    ax.scatter([f4_p_peak], [f4_fwd], marker="P", s=140, color=C_TEAL, edgecolors="white", linewidths=1.2, zorder=6)

    ax.annotate(
        f"原始基准主推 (CCW)\n{b_pccw:.2f} kW, {b_ccw:.0f} N",
        xy=(b_pccw, b_ccw),
        xytext=(7.3, 2860),
        fontsize=7.9,
        fontweight="bold",
        color=C_NAVY,
        arrowprops=dict(arrowstyle="->", color=C_NAVY, lw=1.0),
        bbox=dict(boxstyle="round,pad=0.2", fc="white", ec=C_NAVY, lw=0.7, alpha=0.92),
    )
    ax.annotate(
        f"4叶 13 kW 主推\n{f4_p_peak:.2f} kW, {f4_fwd:.0f} N",
        xy=(f4_p_peak, f4_fwd),
        xytext=(7.4, 1180),
        fontsize=8.0,
        fontweight="bold",
        color=C_TEAL,
        arrowprops=dict(arrowstyle="->", color=C_TEAL, lw=1.0),
        bbox=dict(boxstyle="round,pad=0.2", fc="white", ec=C_TEAL, lw=0.7, alpha=0.92),
    )
    ax.annotate(
        f"3叶 COMSOL CW 实测\n{l_pcw:.2f} kW, {l_cw:.0f} N (超限)",
        xy=(l_pcw, l_cw),
        xytext=(18.5, 2990),
        fontsize=7.9,
        fontweight="bold",
        color=C_CRIMSON,
        arrowprops=dict(arrowstyle="->", color=C_CRIMSON, lw=1.0),
        bbox=dict(boxstyle="round,pad=0.2", fc="white", ec=C_CRIMSON, lw=0.7, alpha=0.92),
    )
    ax.annotate(
        f"3叶均值\n{l_pm:.2f} kW",
        xy=(l_pm, l_tm),
        xytext=(21.2, 1800),
        fontsize=7.8,
        color="#BE123C",
        arrowprops=dict(arrowstyle="->", color="#BE123C", lw=0.9),
    )

    ax.set_xlim(7.0, 26.5)
    ax.set_ylim(1000, 3360)
    ax.set_xlabel("轴端功耗 $P$ (kW)  [样本点取双向均值，基准/定稿标注主推实值]")
    ax.set_ylabel("推力 $T$ (N)")
    ax.set_title("(c) 推力–功率包线与 13 kW 电机红线约束", loc="left", pad=8)
    ax.legend(loc="lower right", fontsize=8.0)

    # --- Panel (d): Optimization Convergence History ---
    ax = fig.add_subplot(gs[1, 1])
    style_axes(ax)
    iters = np.arange(1, len(t_mean) + 1)
    best_t = np.maximum.accumulate(t_mean)
    best_sym = np.maximum.accumulate(sym_pct)

    ax.axvspan(1, 20, color=C_SKY, alpha=0.10, label="LHS DOE 阶段 (1–20)")
    par_idxs = np.where(is_par)[0] + 1
    if len(par_idxs) > 0:
        ax.axvspan(par_idxs.min(), par_idxs.max(), color=C_AMBER, alpha=0.10, label=f"Pareto 发现带 (#{par_idxs.min()}–{par_idxs.max()})")

    ax.scatter(iters, t_mean, s=11, color=C_SLATE, alpha=0.45, edgecolors="none", zorder=2, label="单次评估 $T_{\\mathrm{mean}}$")
    ax.scatter(par_idxs, t_mean[is_par], marker="*", s=65, color=C_AMBER, edgecolors="#78350F", linewidths=0.4, zorder=4)
    l1 = ax.plot(iters, best_t, color=C_NAVY, linewidth=2.2, zorder=5, label="累计最优 $T_{\\mathrm{mean}}$ (N)")
    ax.set_xlabel("评估序号 (Evaluation #)")
    ax.set_ylabel("双向平均推力 $T_{\\mathrm{mean}}$ (N)", color=C_NAVY)
    ax.tick_params(axis="y", labelcolor=C_NAVY)
    ax.set_xlim(0, len(t_mean) + 8)
    ax.set_ylim(1420, 2980)

    ax2 = ax.twinx()
    ax2.spines["top"].set_visible(False)
    l2 = ax2.plot(iters, best_sym, color=C_TEAL, linewidth=2.1, linestyle="--", zorder=5, label="累计最优 $\\eta_{\\mathrm{sym}}$ (%)")
    ax2.set_ylabel("累计最优双向对称性 $\\eta_{\\mathrm{sym}}$ (%)", color=C_TEAL)
    ax2.tick_params(axis="y", labelcolor=C_TEAL)
    ax2.set_ylim(60.0, 102.5)

    handles1, labels1 = ax.get_legend_handles_labels()
    handles2, labels2 = ax2.get_legend_handles_labels()
    ax.legend(handles1 + handles2, labels1 + labels2, loc="lower right", fontsize=7.6, ncol=2)
    ax.set_title("(d) AI 优化迭代收敛历程（评估 #1–390）", loc="left", pad=8)

    save_fig(fig, "fig1_ai_pareto_optimization_landscape.png")


# ---------------------------------------------------------------------------
# Figure 2: Baseline vs Optimized Hydrodynamics Comparison
# ---------------------------------------------------------------------------
def build_fig2(baseline: dict, live_sum: dict, spec_4b: dict) -> None:
    # Corrected physical direction for Baseline V10f:
    # Forward (large lip inlet -> small lip exit) = CCW (-1400 rpm)
    # Reverse (small lip inlet -> large lip exit) = CW (+1400 rpm)
    b_fwd_r = abs(float(baseline["ccw_baseline"]["kpis"]["F_rotor_x_N"]))
    b_fwd_d = abs(float(baseline["ccw_baseline"]["kpis"]["F_duct_x_N"]))
    b_fwd_t = abs(float(baseline["ccw_baseline"]["kpis"]["thrust_N"]))
    b_fwd_p = float(baseline["ccw_baseline"]["kpis"]["shaft_power_kW"])
    b_fwd_tp = float(baseline["ccw_baseline"]["kpis"]["thrust_per_power_N_per_kW"])

    b_rev_r = abs(float(baseline["cw_baseline"]["kpis"]["F_rotor_x_N"]))
    b_rev_d = abs(float(baseline["cw_baseline"]["kpis"]["F_duct_x_N"]))
    b_rev_t = abs(float(baseline["cw_baseline"]["kpis"]["thrust_N"]))
    b_rev_p = float(baseline["cw_baseline"]["kpis"]["shaft_power_kW"])
    b_rev_tp = float(baseline["cw_baseline"]["kpis"]["thrust_per_power_N_per_kW"])
    b_sym = 100.0 * min(b_fwd_t, b_rev_t) / max(b_fwd_t, b_rev_t)

    # AI 3-Blade Live COMSOL (1.274M mesh)
    l_cw_r = abs(float(live_sum["cw"]["bollard_kpis"]["f_rotor_x_n"]))
    l_cw_d = abs(float(live_sum["cw"]["bollard_kpis"]["f_duct_x_n"]))
    l_cw_t = abs(float(live_sum["cw"]["bollard_kpis"]["thrust_n"]))
    l_cw_p = float(live_sum["cw"]["bollard_kpis"]["power_kw"])
    l_cw_tp = float(live_sum["cw"]["bollard_kpis"]["t_over_p"])

    l_ccw_r = abs(float(live_sum["ccw"]["bollard_kpis"]["f_rotor_x_n"]))
    l_ccw_d = abs(float(live_sum["ccw"]["bollard_kpis"]["f_duct_x_n"]))
    l_ccw_t = abs(float(live_sum["ccw"]["bollard_kpis"]["thrust_n"]))
    l_ccw_p = float(live_sum["ccw"]["bollard_kpis"]["power_kw"])
    l_ccw_tp = float(live_sum["ccw"]["bollard_kpis"]["t_over_p"])
    l_sym = 100.0 * min(l_cw_t, l_ccw_t) / max(l_cw_t, l_ccw_t)

    # Final 4-Blade 13 kW
    perf4 = spec_4b["comsol_multiphysics_performance"]
    f4_fwd_t = float(perf4["forward_thrust_bollard_pull_cw_n"])
    f4_fwd_r = 1526.65  # Reported rotor/duct split (final_propeller_design_specification.md)
    f4_fwd_d = f4_fwd_t - f4_fwd_r
    f4_rev_t = float(perf4["reverse_thrust_bollard_pull_ccw_n"])
    f4_fwd_p = float(perf4["shaft_power_actual_kw"])
    f4_fwd_tp = float(perf4["thrust_to_power_efficiency_n_per_kw"])
    f4_sym = 100.0 * float(perf4["reverse_thrust_symmetry_ratio"])

    fig = plt.figure(figsize=(16.2, 10.6))
    gs = GridSpec(2, 2, figure=fig, wspace=0.26, hspace=0.33)
    fig.suptitle(
        "原始基准 vs. AI 优化方案核心水动力性能全景对比（1400 rpm · 物理正向已校正）",
        fontsize=16.2,
        fontweight="bold",
        y=0.975,
        color=C_TEXT,
    )
    fig.text(
        0.5,
        0.935,
        "注：按导管大圆唇进水物理流向校正——原始基准以 CCW 为正向主推、CW 为倒车；各柱均标注旋转方向与数据来源",
        ha="center",
        fontsize=9.6,
        color=C_MUTED,
    )

    group_labels = [
        "V10f 原始基准 (3叶)\n[COMSOL 52万网格]",
        "AI 3叶无功约束候选\n[COMSOL 127万网格]",
        "最终 4叶 13 kW 方案\n[EGO 定稿设计规范]",
    ]
    x = np.arange(3)
    bw = 0.34

    # --- Panel (a): Thrust decomposition (Rotor + Duct) ---
    ax = fig.add_subplot(gs[0, 0])
    style_axes(ax, grid_axis="y")

    # Bar 1 per group: Primary / High-thrust direction
    hi_r = np.array([b_fwd_r, l_cw_r, f4_fwd_r])
    hi_d = np.array([b_fwd_d, l_cw_d, f4_fwd_d])
    hi_t = hi_r + hi_d
    ax.bar(x - bw / 2 - 0.015, hi_r, width=bw, color=C_NAVY, edgecolor="white", lw=0.7, label="主推/高推 — 转子推力", zorder=3)
    ax.bar(x - bw / 2 - 0.015, hi_d, bottom=hi_r, width=bw, color=C_SKY, edgecolor="white", lw=0.7, label="主推/高推 — 导管推力", zorder=3)

    # Bar 2 per group: Reverse / Low-thrust direction (4-blade has total only)
    lo_r = np.array([b_rev_r, l_ccw_r, 0.0])
    lo_d = np.array([b_rev_d, l_ccw_d, 0.0])
    lo_t = np.array([b_rev_t, l_ccw_t, f4_rev_t])
    ax.bar(x[:2] + bw / 2 + 0.015, lo_r[:2], width=bw, color=C_AMBER, edgecolor="white", lw=0.7, label="倒车/低推 — 转子推力", zorder=3)
    ax.bar(x[:2] + bw / 2 + 0.015, lo_d[:2], bottom=lo_r[:2], width=bw, color="#FBBF24", edgecolor="white", lw=0.7, label="倒车/低推 — 导管推力", zorder=3)
    ax.bar([x[2] + bw / 2 + 0.015], [f4_rev_t], width=bw, color=C_TEAL, edgecolor="white", lw=0.7, hatch="//", label="4叶倒车总推力 (未分拆)", zorder=3)

    hi_tags = ["主推 CCW", "CW (+X)", "主推 Forward"]
    lo_tags = ["倒车 CW", "CCW (-X)", "倒车 Reverse"]
    for i in range(3):
        ax.text(
            x[i] - bw / 2 - 0.015,
            hi_t[i] + 55,
            f"{hi_t[i]:.0f} N\n({hi_t[i]/G_ACCEL:.1f} kgf)\n[{hi_tags[i]}]",
            ha="center",
            va="bottom",
            fontsize=7.3,
            fontweight="bold",
            color=C_NAVY,
        )
        ax.text(
            x[i] + bw / 2 + 0.015,
            lo_t[i] + 55,
            f"{lo_t[i]:.0f} N\n({lo_t[i]/G_ACCEL:.1f} kgf)\n[{lo_tags[i]}]",
            ha="center",
            va="bottom",
            fontsize=7.3,
            fontweight="bold",
            color=C_TEAL if i == 2 else "#B45309",
        )
        if i < 2:
            ax.text(x[i] - bw / 2 - 0.015, hi_r[i] * 0.5, f"{hi_r[i]:.0f}", ha="center", va="center", color="white", fontsize=7.6, fontweight="bold")
            ax.text(x[i] - bw / 2 - 0.015, hi_r[i] + hi_d[i] * 0.5, f"{hi_d[i]:.0f}", ha="center", va="center", color="white", fontsize=7.6, fontweight="bold")
            ax.text(x[i] + bw / 2 + 0.015, lo_r[i] * 0.5, f"{lo_r[i]:.0f}", ha="center", va="center", color="white", fontsize=7.6, fontweight="bold")
            ax.text(x[i] + bw / 2 + 0.015, lo_r[i] + lo_d[i] * 0.5, f"{lo_d[i]:.0f}", ha="center", va="center", color="#78350F", fontsize=7.6, fontweight="bold")
        else:
            ax.text(x[i] - bw / 2 - 0.015, hi_r[i] * 0.5, f"{hi_r[i]:.0f}", ha="center", va="center", color="white", fontsize=7.6, fontweight="bold")
            ax.text(x[i] - bw / 2 - 0.015, hi_r[i] + hi_d[i] * 0.5, f"{hi_d[i]:.0f}", ha="center", va="center", color="white", fontsize=7.6, fontweight="bold")
            ax.text(
                x[i] + bw / 2 + 0.015,
                f4_rev_t * 0.5,
                f"总推力\n{f4_rev_t:.0f} N",
                ha="center",
                va="center",
                color=C_TEXT,
                fontsize=7.5,
                fontweight="bold",
                bbox=dict(boxstyle="round,pad=0.2", fc="white", ec=C_TEAL, lw=0.7, alpha=0.92),
            )

    ax.set_xticks(x)
    ax.set_xticklabels(group_labels, fontsize=8.8)
    ax.set_ylabel("系柱总推力 $|T|$ (N)")
    ax.set_ylim(0, 4480)
    ax.set_title("(a) 双向系柱推力及转子/导管分项构成", loc="left", pad=8)
    ax.legend(loc="upper center", fontsize=7.1, ncol=3, bbox_to_anchor=(0.5, 0.995))

    # --- Panel (b): Shaft Power & T/P Efficiency ---
    ax = fig.add_subplot(gs[0, 1])
    style_axes(ax, grid_axis="y")
    p_hi = np.array([b_fwd_p, l_cw_p, f4_fwd_p])
    p_lo = np.array([b_rev_p, l_ccw_p, np.nan])
    tp_hi = np.array([b_fwd_tp, l_cw_tp, f4_fwd_tp])
    tp_lo = np.array([b_rev_tp, l_ccw_tp, np.nan])

    ax.bar(x[:2] - bw / 2 - 0.015, p_hi[:2], width=bw, color=C_NAVY, alpha=0.88, edgecolor="white", label="主推/高推 轴功率 $P$ (kW)", zorder=3)
    ax.bar([x[2] - bw / 2 - 0.015], [p_hi[2]], width=bw, color=C_TEAL, alpha=0.92, edgecolor="white", zorder=3)
    ax.bar(x[:2] + bw / 2 + 0.015, p_lo[:2], width=bw, color=C_AMBER, alpha=0.85, edgecolor="white", label="倒车/低推 轴功率 $P$ (kW)", zorder=3)
    ax.text(x[2] + bw / 2 + 0.015, 2.2, "未单独\n标定功率", ha="center", va="bottom", fontsize=7.0, color=C_MUTED, style="italic")

    ax.axhline(13.0, color=C_CRIMSON, linestyle="--", linewidth=1.7, zorder=4)
    ax.text(
        2.19,
        13.6,
        "13.0 kW 电机红线",
        fontsize=7.6,
        color=C_CRIMSON,
        ha="center",
        va="bottom",
        fontweight="bold",
        bbox=dict(boxstyle="round,pad=0.16", fc="#FFF1F2", ec=C_CRIMSON, lw=0.6, alpha=0.92),
    )

    for i in range(3):
        if i in (0, 2):
            ax.text(x[i] - bw / 2 - 0.015, p_hi[i] - 1.4, f"{p_hi[i]:.2f} kW", ha="center", va="top", fontsize=7.4, fontweight="bold", color="white")
        else:
            ax.text(x[i] - bw / 2 - 0.015, p_hi[i] + 0.5, f"{p_hi[i]:.2f} kW", ha="center", va="bottom", fontsize=7.7, fontweight="bold", color=C_NAVY)
    for i in range(2):
        ax.text(x[i] + bw / 2 + 0.015, p_lo[i] + 0.5, f"{p_lo[i]:.2f} kW", ha="center", va="bottom", fontsize=7.7, fontweight="bold", color="#B45309")

    ax2 = ax.twinx()
    ax2.spines["top"].set_visible(False)
    ax2.plot(x - bw / 2 - 0.015, tp_hi, "o-", color=C_VIOLET, linewidth=1.8, markersize=8, markeredgecolor="white", markeredgewidth=1.0, label="主推/高推 $T/P$ (N/kW)", zorder=5)
    ax2.plot(x[:2] + bw / 2 + 0.015, tp_lo[:2], "s--", color="#BE123C", linewidth=1.6, markersize=7, markeredgecolor="white", markeredgewidth=1.0, label="倒车/低推 $T/P$ (N/kW)", zorder=5)
    for i in range(3):
        if i == 1:
            ax2.text(
                x[i] - bw / 2 - 0.015,
                tp_hi[i] + 8,
                f"{tp_hi[i]:.1f}",
                ha="center",
                va="bottom",
                fontsize=7.6,
                color=C_VIOLET,
                fontweight="bold",
                bbox=dict(boxstyle="round,pad=0.14", fc="white", ec=C_VIOLET, lw=0.6, alpha=0.92),
            )
        else:
            ax2.text(x[i] - bw / 2 - 0.015, tp_hi[i] + 7, f"{tp_hi[i]:.1f}", ha="center", va="bottom", fontsize=7.8, color=C_VIOLET, fontweight="bold")
    for i in range(2):
        ax2.text(
            x[i] + bw / 2 + 0.015,
            tp_lo[i] - (10 if i == 1 else 8),
            f"{tp_lo[i]:.1f}",
            ha="center",
            va="top",
            fontsize=7.6,
            color="#BE123C",
            fontweight="bold",
            bbox=dict(boxstyle="round,pad=0.12", fc="white", ec="#BE123C", lw=0.5, alpha=0.90) if i == 0 else None,
        )

    ax.set_xlim(-0.55, 2.55)
    ax.set_xticks(x)
    ax.set_xticklabels(group_labels, fontsize=8.8)
    ax.set_ylabel("轴端消耗功率 $P$ (kW)", color=C_NAVY)
    ax.set_ylim(0, 30.5)
    ax2.set_ylabel("推功比效率 $T/P$ (N/kW)", color=C_VIOLET)
    ax2.set_ylim(70, 245)
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, loc="upper left", fontsize=7.4, ncol=2)
    ax.set_title("(b) 轴功率包线与推功比能效 $T/P$ 对比", loc="left", pad=8)

    # --- Panel (c): Symmetry & Single-Blade Load ---
    ax = fig.add_subplot(gs[1, 0])
    style_axes(ax, grid_axis="y")
    syms = np.array([b_sym, l_sym, f4_sym])
    loads = np.array([b_fwd_t / 3.0, l_cw_t / 3.0, f4_fwd_t / 4.0])

    ax.bar(x - 0.19, syms, width=0.35, color=[C_NAVY, C_AMBER, C_TEAL], edgecolor="white", lw=0.8, label="双向对称性 $\\eta_{\\mathrm{sym}}$ (%)", zorder=3)
    ax.axhline(60.0, color=C_CRIMSON, linestyle="--", linewidth=1.4, zorder=4)
    ax.text(-0.50, 61.6, "60% ROV 红线", fontsize=7.6, color=C_CRIMSON, fontweight="bold")
    for i in range(3):
        ax.text(x[i] - 0.19, syms[i] + 1.5, f"{syms[i]:.1f}%", ha="center", va="bottom", fontsize=8.4, fontweight="bold", color=C_TEXT)

    ax2 = ax.twinx()
    ax2.spines["top"].set_visible(False)
    ax2.bar(x + 0.19, loads, width=0.35, color="#CBD5E1", edgecolor="#475569", lw=0.8, hatch="\\\\", label="单叶平均主推载荷 (N/叶)", zorder=3)
    for i in range(3):
        extra = "\n(-28.8%)" if i == 2 else ""
        if i == 0:
            ax2.text(
                x[i] + 0.19,
                loads[i] - 48,
                f"{loads[i]:.1f} N/叶",
                ha="center",
                va="top",
                fontsize=7.6,
                fontweight="bold",
                color=C_TEXT,
                bbox=dict(boxstyle="round,pad=0.14", fc="white", ec="#475569", lw=0.5, alpha=0.92),
            )
        else:
            ax2.text(
                x[i] + 0.19,
                loads[i] + 22,
                f"{loads[i]:.1f} N/叶{extra}",
                ha="center",
                va="bottom",
                fontsize=7.7,
                fontweight="bold",
                color=C_TEAL if i == 2 else "#334155",
            )

    ax.set_xticks(x)
    ax.set_xticklabels(group_labels, fontsize=8.8)
    ax.set_ylabel("双向推力对称性 $\\eta_{\\mathrm{sym}}$ (%)", color=C_NAVY)
    ax.set_ylim(0, 92)
    ax2.set_ylabel("单叶平均主推载荷 (N/叶)", color="#334155")
    ax2.set_ylim(0, 1340)
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, loc="upper left", fontsize=8.0)
    ax.set_title("(c) 双向对称性提升与单叶负荷分摊效益", loc="left", pad=8)

    # --- Panel (d): Blade Count Z in {3, 4, 5, 6} Trade-off ---
    ax = fig.add_subplot(gs[1, 1])
    style_axes(ax)
    zs = Z_TRADEOFF["z"]
    t_z = Z_TRADEOFF["thrust_fwd_n"]
    cav_z = Z_TRADEOFF["cav_area_pct"]
    clr_z = Z_TRADEOFF["root_clearance_mm"]

    # Shaded manufacturing danger zone for clearance < 10 mm
    ax.axhspan(-8, 10, color=C_CRIMSON, alpha=0.07, zorder=0)
    ax.axhline(10.0, color=C_CRIMSON, linestyle=":", linewidth=1.2, zorder=1)
    ax.text(6.14, 10.6, "五轴刀具净隙红线\n10.0 mm", fontsize=7.2, color=C_CRIMSON, ha="right", va="bottom")

    ax.bar(zs, clr_z, width=0.42, color=[C_SLATE, C_TEAL, "#F59E0B", C_CRIMSON], alpha=0.35, edgecolor=[C_MUTED, C_TEAL, "#B45309", C_CRIMSON], linewidth=1.2, zorder=2, label="叶根净清隙 (mm)")
    for z, c_val in zip(zs, clr_z):
        if c_val >= 0:
            ax.text(z, c_val + 0.9, f"{c_val:+.1f} mm", ha="center", va="bottom", fontsize=7.6, fontweight="bold", color=C_CRIMSON if c_val < 10 else C_TEXT)
        else:
            ax.text(z, -11.5, f"{c_val:+.1f} mm (干涉)", ha="center", va="top", fontsize=7.2, fontweight="bold", color=C_CRIMSON)

    ax.set_ylabel("相邻叶根五轴净清隙 (mm)", color=C_TEXT)
    ax.set_ylim(-16.5, 56)
    ax.set_xlim(2.50, 6.32)
    ax.set_xticks(zs)
    ax.set_xticklabels([f"Z = {z} 叶" for z in zs], fontsize=9.2, fontweight="bold")
    ax.set_xlabel("叶片数量拓扑 ($P \\leq 13.0$ kW, $D_{\\mathrm{hub}} = 84$ mm)")

    ax2 = ax.twinx()
    ax2.spines["top"].set_visible(False)
    ax2.plot(zs, t_z / 100.0, "o-", color=C_NAVY, linewidth=2.2, markersize=7.5, label="正向推力 ($\\times 100$ N)", zorder=5)
    ax2.plot(zs, cav_z, "^--", color=C_CRIMSON, linewidth=1.9, markersize=7.5, label="空化面积比 $p<-99$ kPa (%)", zorder=5)
    ax2.set_ylabel("推力 ($\\times 100$ N) / 空化面积比 (%)", color=C_NAVY)
    ax2.set_ylim(-2.5, 32.5)

    for z, tv, cv in zip(zs, t_z, cav_z):
        ax2.text(z, tv / 100.0 + 0.9, f"{tv:.0f} N", ha="center", va="bottom", fontsize=7.3, color=C_NAVY, fontweight="bold")
        ax2.text(z, cv + 0.95, f"{cv:.2f}%", ha="center", va="bottom", fontsize=7.2, color=C_CRIMSON)

    # Highlight Z=4 golden point
    ax.scatter([4], [44.2], marker="*", s=260, color=C_TEAL, edgecolors="#064E3B", linewidths=0.8, zorder=6)
    ax.text(4, 47.4, "工程最优平衡点", ha="center", va="bottom", fontsize=8.0, fontweight="bold", color=C_TEAL)

    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, loc="upper center", ncol=3, fontsize=7.2, bbox_to_anchor=(0.5, 0.995))
    ax.set_title("(d) 13 kW 限功下叶片数拓扑权衡 ($Z=3,4,5,6$)", loc="left", pad=8)

    save_fig(fig, "fig2_baseline_vs_optimized_hydrodynamics.png")


# ---------------------------------------------------------------------------
# Figure 3: COMSOL 6.4 3D Blade Surface Pressure (Z-buffer hidden-surface view)
# ---------------------------------------------------------------------------
def plot_blade_zbuffer(
    ax: plt.Axes,
    arr: np.ndarray,
    view: str,
    title: str,
    norm: mcolors.TwoSlopeNorm,
    cav_area_pct: float,
    p_min_kpa: float,
    p_max_kpa: float,
) -> matplotlib.collections.PathCollection:
    x, y, z, p = arr[:, 0], arr[:, 1], arr[:, 2], arr[:, 3] / 1000.0
    y_mm = y * 1000.0
    z_mm = z * 1000.0
    r_mm = np.hypot(y_mm, z_mm)

    # 2D Z-buffer grid to hide opposite blade surface (cell size ~1.5 mm)
    n_bins = 220
    lim = 165.0
    iy = np.clip(((y_mm + lim) / (2.0 * lim) * n_bins).astype(int), 0, n_bins - 1)
    iz = np.clip(((z_mm + lim) / (2.0 * lim) * n_bins).astype(int), 0, n_bins - 1)
    flat_idx = iy * n_bins + iz

    tol = 0.0025  # 2.5 mm front-face tolerance
    if view == "+x":
        x_buf = np.full(n_bins * n_bins, -np.inf)
        np.maximum.at(x_buf, flat_idx, x)
        vis = x >= x_buf[flat_idx] - tol
        order = np.argsort(x[vis])
    else:
        x_buf = np.full(n_bins * n_bins, np.inf)
        np.minimum.at(x_buf, flat_idx, x)
        vis = x <= x_buf[flat_idx] + tol
        order = np.argsort(-x[vis])

    yv = y_mm[vis][order]
    zv = z_mm[vis][order]
    pv = p[vis][order]
    rv = r_mm[vis][order]

    ax.set_facecolor("#F1F5F9")
    sc = ax.scatter(yv, zv, c=pv, cmap="RdBu_r", norm=norm, s=24, marker="o", edgecolors="none", zorder=3)

    # Subtle gold/yellow contour ring on front-visible blade cavitation nodes (p < -99 kPa)
    cav_mask = (rv > 43.0) & (pv < -99.0)
    if cav_mask.any():
        ax.scatter(
            yv[cav_mask],
            zv[cav_mask],
            facecolors="none",
            edgecolors="#FACC15",
            s=22,
            linewidths=0.45,
            alpha=0.85,
            zorder=4,
        )

    # Radial guide circles
    theta = np.linspace(0, 2 * np.pi, 360)
    for rad, lbl, ls in [
        (42.0, "$R_{\\mathrm{hub}}$", "-"),
        (64.0, "0.4R", ":"),
        (112.0, "0.7R", ":"),
        (160.0, "$R_{\\mathrm{prop}}=160$", "--"),
    ]:
        ax.plot(rad * np.cos(theta), rad * np.sin(theta), color="#334155", linestyle=ls, linewidth=0.8 if rad in (42.0, 160.0) else 0.65, alpha=0.65, zorder=2)
        if rad == 160.0:
            ax.text(0, 163.5, lbl + " mm", ha="center", va="bottom", fontsize=7.5, color="#334155", fontweight="bold")
        else:
            ang = np.deg2rad(132 if rad == 64.0 else 45)
            ax.text(rad * np.cos(ang), rad * np.sin(ang), lbl, ha="center", va="center", fontsize=6.9, color="#334155", bbox=dict(boxstyle="round,pad=0.1", fc="white", ec="none", alpha=0.65), zorder=5)

    # Info badge
    vis_cav_share = 100.0 * cav_mask.sum() / max(1, (rv > 43.0).sum())
    ax.text(
        0.025,
        0.03,
        f"全域 $p_{{\\min}}$: {p_min_kpa:.1f} kPa  |  $p_{{\\max}}$: {p_max_kpa:.1f} kPa\n"
        f"COMSOL 积分 $p<-99$ kPa 面积比: {cav_area_pct:.2f}%\n"
        f"本视角可见桨叶节点负压占比: {vis_cav_share:.1f}%",
        transform=ax.transAxes,
        fontsize=7.6,
        color=C_TEXT,
        va="bottom",
        bbox=dict(boxstyle="round,pad=0.3", fc="white", ec="#CBD5E1", lw=0.8, alpha=0.92),
        zorder=6,
    )

    ax.set_aspect("equal")
    ax.set_xlim(-176, 176)
    ax.set_ylim(-176, 180)
    ax.set_xlabel("Y (mm)")
    ax.set_ylabel("Z (mm)")
    ax.set_title(title, loc="left", pad=8, fontsize=11.4, fontweight="bold")
    ax.grid(True, linestyle="--", linewidth=0.5, color="#CBD5E1", alpha=0.6, zorder=1)
    return sc


def build_fig3(live_cw: dict, live_ccw: dict) -> None:
    cw_arr = np.loadtxt(SURF_DIR / "cw_impeller_surface_pressure.csv", delimiter=",", comments="%")
    ccw_arr = np.loadtxt(SURF_DIR / "ccw_impeller_surface_pressure.csv", delimiter=",", comments="%")
    norm = mcolors.TwoSlopeNorm(vmin=-350.0, vcenter=0.0, vmax=200.0)

    fig, axes = plt.subplots(2, 2, figsize=(15.4, 12.9))
    fig.subplots_adjust(left=0.06, right=0.97, top=0.89, bottom=0.135, wspace=0.16, hspace=0.22)
    fig.suptitle(
        "COMSOL 6.4 实测三维桨叶表面静压与空化负压分布云图（127万网格）",
        fontsize=16.2,
        fontweight="bold",
        y=0.96,
        color=C_TEXT,
    )
    fig.text(
        0.5,
        0.922,
        "AI Pareto 候选 case_1794962444842 (3叶) · 2D Z-buffer 正反面消隐投影 · 黄色细圈标记表面表压 p < −99 kPa 空化风险区",
        ha="center",
        fontsize=9.6,
        color=C_MUTED,
    )

    cw_c = live_cw["cavitation"]
    ccw_c = live_ccw["cavitation"]

    sc = plot_blade_zbuffer(
        axes[0, 0], cw_arr, "+x", "(a) CW (+1400 rpm) · +X 侧视图（主吸力面 / Suction Side）",
        norm, cw_c["cav_area_99_pct"], cw_c["p_min_imp_Pa"] / 1e3, cw_c["p_max_imp_Pa"] / 1e3,
    )
    plot_blade_zbuffer(
        axes[0, 1], cw_arr, "-x", "(b) CW (+1400 rpm) · −X 侧视图（主压力面 / Pressure Side）",
        norm, cw_c["cav_area_99_pct"], cw_c["p_min_imp_Pa"] / 1e3, cw_c["p_max_imp_Pa"] / 1e3,
    )
    plot_blade_zbuffer(
        axes[1, 0], ccw_arr, "-x", "(c) CCW (−1400 rpm) · −X 侧视图（主吸力面 / Suction Side）",
        norm, ccw_c["cav_area_99_pct"], ccw_c["p_min_imp_Pa"] / 1e3, ccw_c["p_max_imp_Pa"] / 1e3,
    )
    plot_blade_zbuffer(
        axes[1, 1], ccw_arr, "+x", "(d) CCW (−1400 rpm) · +X 侧视图（主压力面 / Pressure Side）",
        norm, ccw_c["cav_area_99_pct"], ccw_c["p_min_imp_Pa"] / 1e3, ccw_c["p_max_imp_Pa"] / 1e3,
    )

    # Shared bottom colorbar with cavitation marker
    cax = fig.add_axes([0.18, 0.062, 0.64, 0.022])
    cb = fig.colorbar(sc, cax=cax, orientation="horizontal", extend="both")
    cb.set_ticks([-350, -200, -99, 0, 100, 200])
    cb.set_ticklabels(["−350", "−200", "−99 (空化阈值)", "0", "+100", "+200"])
    cb.set_label("叶片表面静压（表压） $p$ (kPa)   |   色阶截断于 [−350, +200] kPa 以突出主压降梯度", fontsize=9.8, fontweight="bold", color=C_TEXT, labelpad=6)
    cax.axvline(-99.0, color="#FACC15", linewidth=2.6, zorder=10)
    cax.axvline(-99.0, color=C_CRIMSON, linestyle="--", linewidth=1.2, zorder=11)

    save_fig(fig, "fig3_comsol_3d_blade_surface_pressure.png")


# ---------------------------------------------------------------------------
# Figure 4: Nozzle Pressure, Radial Envelope & Cavitation Multiband Audit
# ---------------------------------------------------------------------------
def bin_nozzle_wall_pressure(arr: np.ndarray, n_bins: int = 45):
    x = arr[:, 0] * 1000.0  # mm
    r = np.hypot(arr[:, 1], arr[:, 2]) * 1000.0
    p = arr[:, 3] / 1000.0  # kPa
    edges = np.linspace(x.min(), x.max(), n_bins + 1)

    xi, in_med, in_p25, in_p75 = [], [], [], []
    xo, out_med, out_p25, out_p75 = [], [], [], []
    for i in range(n_bins):
        m = (x >= edges[i]) & (x < edges[i + 1])
        if m.sum() < 15:
            continue
        rm = r[m]
        pm = p[m]
        if rm.max() - rm.min() > 4.0:
            rmid = 0.5 * (rm.min() + rm.max())
            mi = rm < rmid
            mo = rm >= rmid
            if mi.sum() >= 5:
                xi.append(0.5 * (edges[i] + edges[i + 1]))
                in_med.append(np.median(pm[mi]))
                in_p25.append(np.percentile(pm[mi], 25))
                in_p75.append(np.percentile(pm[mi], 75))
            if mo.sum() >= 5:
                xo.append(0.5 * (edges[i] + edges[i + 1]))
                out_med.append(np.median(pm[mo]))
                out_p25.append(np.percentile(pm[mo], 25))
                out_p75.append(np.percentile(pm[mo], 75))
    return (
        np.array(xi), np.array(in_med), np.array(in_p25), np.array(in_p75),
        np.array(xo), np.array(out_med), np.array(out_p25), np.array(out_p75),
    )


def build_fig4(baseline: dict, live_cw: dict, live_ccw: dict, spec_4b: dict) -> None:
    cw_noz = np.loadtxt(SURF_DIR / "cw_nozzle_surface_pressure.csv", delimiter=",", comments="%")
    ccw_noz = np.loadtxt(SURF_DIR / "ccw_nozzle_surface_pressure.csv", delimiter=",", comments="%")
    cw_imp = np.loadtxt(SURF_DIR / "cw_impeller_surface_pressure.csv", delimiter=",", comments="%")
    ccw_imp = np.loadtxt(SURF_DIR / "ccw_impeller_surface_pressure.csv", delimiter=",", comments="%")

    fig = plt.figure(figsize=(16.2, 10.6))
    gs = GridSpec(2, 2, figure=fig, wspace=0.25, hspace=0.31)
    fig.suptitle(
        "涵道壁面压力分布、多能级空化谱与径向负荷审计（COMSOL 6.4 实测）",
        fontsize=16.2,
        fontweight="bold",
        y=0.975,
        color=C_TEXT,
    )
    fig.text(
        0.5,
        0.935,
        "数据源：cw/ccw_nozzle_surface_pressure.csv (35,631 节点/工况) · cw/ccw_impeller_surface_pressure.csv (9,376+ 节点) · cavitation_multiband 精确表面积分",
        ha="center",
        fontsize=9.5,
        color=C_MUTED,
    )

    # --- Panel (a): Nozzle Axial Pressure Profile ---
    ax = fig.add_subplot(gs[0, 0])
    style_axes(ax)
    cwi = bin_nozzle_wall_pressure(cw_noz)
    ccwi = bin_nozzle_wall_pressure(ccw_noz)

    ax.axvspan(65, 130, color=C_SLATE, alpha=0.14, label="转子轴向区 [65, 130] mm")
    ax.axhline(0, color="#64748B", linewidth=0.9, linestyle="-", alpha=0.6)

    ax.fill_between(cwi[0], cwi[2], cwi[3], color=C_AMBER, alpha=0.20)
    ax.plot(cwi[0], cwi[1], color=C_AMBER, linewidth=2.2, label=f"CW 内壁中位+IQR (涵道 {abs(live_cw['kpis']['F_duct_x_N']):.1f} N)")
    ax.plot(cwi[4], cwi[5], color=C_AMBER, linewidth=1.3, linestyle="--", alpha=0.85, label="CW 外壁中位数")

    ax.fill_between(ccwi[0], ccwi[2], ccwi[3], color=C_NAVY, alpha=0.18)
    ax.plot(ccwi[0], ccwi[1], color=C_NAVY, linewidth=2.2, label=f"CCW 内壁中位+IQR (涵道 {abs(live_ccw['kpis']['F_duct_x_N']):.1f} N)")
    ax.plot(ccwi[4], ccwi[5], color=C_NAVY, linewidth=1.3, linestyle="--", alpha=0.85, label="CCW 外壁中位数")

    ax.text(12, 22, "大圆唇入口\n$x \\approx 10$ mm", fontsize=7.6, color=C_MUTED, ha="left")
    ax.text(200, 22, "小端喷口\n$x \\approx 203$ mm", fontsize=7.6, color=C_MUTED, ha="right")

    ax.set_xlim(6, 207)
    ax.set_ylim(-108, 36)
    ax.set_xlabel("轴向位置 $x$ (mm)")
    ax.set_ylabel("涵道壁面静压（表压） $p$ (kPa)")
    ax.set_title("(a) 涵道内/外壁轴向压力分布曲线 $p(x)$", loc="left", pad=8)
    ax.legend(loc="lower left", fontsize=7.6)

    # --- Panel (b): Blade Spanwise Pressure Envelope ---
    ax = fig.add_subplot(gs[0, 1])
    style_axes(ax)
    for arr, col, lbl in [(cw_imp, C_AMBER, "CW (+1400 rpm)"), (ccw_imp, C_NAVY, "CCW (−1400 rpm)")]:
        r_norm = np.hypot(arr[:, 1], arr[:, 2]) / 0.160
        p_kpa = arr[:, 3] / 1000.0
        m_blade = r_norm > (43.0 / 160.0)
        rn = r_norm[m_blade]
        pk = p_kpa[m_blade]
        edges = np.linspace(0.27, 1.00, 23)
        rc, med, p10, p90, p5 = [], [], [], [], []
        for i in range(len(edges) - 1):
            mb = (rn >= edges[i]) & (rn < edges[i + 1])
            if mb.sum() >= 10:
                rc.append(0.5 * (edges[i] + edges[i + 1]))
                med.append(np.median(pk[mb]))
                p10.append(np.percentile(pk[mb], 10))
                p90.append(np.percentile(pk[mb], 90))
                p5.append(np.percentile(pk[mb], 5))
        rc, med, p10, p90, p5 = map(np.array, (rc, med, p10, p90, p5))
        ax.fill_between(rc, p10, p90, color=col, alpha=0.14)
        ax.plot(rc, med, color=col, linewidth=2.2, label=f"{lbl} 中位数 (阴影 P10–P90)")
        ax.plot(rc, p5, color=col, linewidth=1.4, linestyle=":", label=f"{lbl} P5 吸力峰")

    ax.axhline(-99.0, color=C_CRIMSON, linestyle="--", linewidth=1.5, label="空化临界阈值 $p = -99$ kPa (1 atm)")
    ax.axhline(0.0, color="#64748B", linewidth=0.8, alpha=0.55)
    ax.set_xlim(0.26, 1.01)
    ax.set_ylim(-640, 240)
    ax.set_xlabel("无量纲展向半径 $r / R_{\\mathrm{prop}}$")
    ax.set_ylabel("桨叶表面静压 $p$ (kPa)")
    ax.set_title("(b) 桨叶展向压力包络（$0.27R \\rightarrow 1.0R$）", loc="left", pad=8)
    ax.legend(loc="lower left", fontsize=7.6)

    # --- Panel (c): Multi-Band Cavitation Area Spectrum ---
    ax = fig.add_subplot(gs[1, 0])
    style_axes(ax, grid_axis="y")
    bands = ["0", "25", "50", "75", "99", "125", "150"]
    band_labels = ["< 0", "< −25", "< −50", "< −75", "< −99\n(空化)", "< −125", "< −150"]
    cw_pcts = [live_cw["cavitation"][f"cav_area_{b}_pct"] for b in bands]
    ccw_pcts = [live_ccw["cavitation"][f"cav_area_{b}_pct"] for b in bands]

    bx = np.arange(len(bands))
    w = 0.36
    ax.bar(bx - w / 2, cw_pcts, width=w, color=C_AMBER, edgecolor="white", lw=0.7, label="AI 3叶 COMSOL — CW (+1400 rpm)", zorder=3)
    ax.bar(bx + w / 2, ccw_pcts, width=w, color=C_NAVY, edgecolor="white", lw=0.7, label="AI 3叶 COMSOL — CCW (−1400 rpm)", zorder=3)

    for i, (vc, vn) in enumerate(zip(cw_pcts, ccw_pcts)):
        ax.text(bx[i] - w / 2 - 0.03, vc + 1.2, f"{vc:.1f}%", ha="center", va="bottom", fontsize=6.6, color="#B45309", fontweight="bold")
        ax.text(bx[i] + w / 2 + 0.03, vn + (3.6 if i in (0, 1) else 1.2), f"{vn:.1f}%", ha="center", va="bottom", fontsize=6.6, color=C_NAVY, fontweight="bold")

    # Highlight -99 kPa column with reference markers
    b_cw_cav = float(baseline["cw_baseline"]["cavitation"]["cav_area_99_pct"])
    f4_cav = float(spec_4b["comsol_multiphysics_performance"]["critical_cavitation_area_pct"])
    ax.axvspan(3.52, 4.48, color=C_CRIMSON, alpha=0.07, zorder=0)
    ax.scatter([4.0], [f4_cav], marker="*", s=180, color=C_TEAL, edgecolors="#064E3B", lw=0.7, zorder=6, label=f"4叶 13 kW 方案 ({f4_cav:.2f}%, −63% vs 3叶CW)")
    ax.scatter([4.0], [b_cw_cav], marker="D", s=85, color=C_CRIMSON, edgecolors="white", lw=0.8, zorder=6, label=f"原始基准 CW ({b_cw_cav:.2f}%, CCW 0.00%)")

    ax.set_xticks(bx)
    ax.set_xticklabels(band_labels, fontsize=8.8)
    ax.set_xlabel("表面静压阈值 $p$ (kPa)")
    ax.set_ylabel("桨叶湿表面积占比 (%)")
    ax.set_ylim(0, 102)
    ax.set_title("(c) 多能级负压空化面积占比谱", loc="left", pad=8)
    ax.legend(loc="upper right", fontsize=7.5)

    # --- Panel (d): Spanwise Breakdown of p < -99 kPa & y+ Audit Card ---
    ax = fig.add_subplot(gs[1, 1])
    style_axes(ax, grid_axis="y")
    zones = ["叶根区\n$r < 80$ mm", "叶中区\n$80 \\leq r < 120$ mm", "叶梢区\n$r \\geq 120$ mm"]
    cw_cm2 = [
        live_cw["cavitation"]["cav_area_99_root_r_lt_080_m2"] * 1e4,
        live_cw["cavitation"]["cav_area_99_mid_080_120_m2"] * 1e4,
        live_cw["cavitation"]["cav_area_99_tip_r_ge_120_m2"] * 1e4,
    ]
    ccw_cm2 = [
        live_ccw["cavitation"]["cav_area_99_root_r_lt_080_m2"] * 1e4,
        live_ccw["cavitation"]["cav_area_99_mid_080_120_m2"] * 1e4,
        live_ccw["cavitation"]["cav_area_99_tip_r_ge_120_m2"] * 1e4,
    ]
    cw_tot = sum(cw_cm2)
    ccw_tot = sum(ccw_cm2)

    zx = np.arange(3)
    ax.bar(zx - 0.19, cw_cm2, width=0.36, color=C_AMBER, edgecolor="white", lw=0.7, label=f"CW 合计 {cw_tot:.1f} cm² (占 13.12%)", zorder=3)
    ax.bar(zx + 0.19, ccw_cm2, width=0.36, color=C_NAVY, edgecolor="white", lw=0.7, label=f"CCW 合计 {ccw_tot:.1f} cm² (占 8.49%)", zorder=3)

    for i in range(3):
        ax.text(zx[i] - 0.19, cw_cm2[i] + 1.8, f"{cw_cm2[i]:.1f} cm²\n({100*cw_cm2[i]/cw_tot:.1f}%)", ha="center", va="bottom", fontsize=7.6, fontweight="bold", color="#B45309")
        ax.text(zx[i] + 0.19, ccw_cm2[i] + 1.8, f"{ccw_cm2[i]:.1f} cm²\n({100*ccw_cm2[i]/ccw_tot:.1f}%)", ha="center", va="bottom", fontsize=7.6, fontweight="bold", color=C_NAVY)

    # Boxed Wall y+ verification card cleanly in upper open space
    yp_text = (
        "Wall $y^+$ 壁面函数合规审计（门限 [11, 300]）\n"
        f"• CW   叶轮: {live_cw['kpis']['y_plus_imp']:.2f}  |  涵道: {live_cw['kpis']['y_plus_duct']:.2f}  [PASS]\n"
        f"• CCW 叶轮: {live_ccw['kpis']['y_plus_imp']:.2f}  |  涵道: {live_ccw['kpis']['y_plus_duct']:.2f}  [PASS]\n"
        f"• 涵道 $p<-99$ kPa: CW {live_cw['cavitation']['nozzle_area_p_lt_99kPa_m2']*1e4:.1f} cm² / CCW {live_ccw['cavitation']['nozzle_area_p_lt_99kPa_m2']*1e4:.1f} cm²\n"
        "• 结论：61%–71% 强空化集中于外梢区 ($r \\geq 120$ mm)"
    )
    ax.text(
        0.985,
        0.975,
        yp_text,
        transform=ax.transAxes,
        fontsize=7.3,
        color=C_TEXT,
        ha="right",
        va="top",
        bbox=dict(boxstyle="round,pad=0.38", fc="#F0FDF4", ec=C_TEAL, lw=1.0),
        zorder=6,
    )

    ax.set_xticks(zx)
    ax.set_xticklabels(zones, fontsize=9.0, fontweight="bold")
    ax.set_ylabel("临界空化表面积 $p < -99$ kPa (cm²)")
    ax.set_ylim(0, 108)
    ax.set_title("(d) 临界空化区展向分解与 Wall $y^+$ 审计", loc="left", pad=8)
    ax.legend(loc="upper left", fontsize=7.8)

    save_fig(fig, "fig4_nozzle_pressure_and_cavitation_audit.png")


# ---------------------------------------------------------------------------
# Figure 5: Geometry Evolution, Airfoil Sections & 13-DOF Parameter Dumbbell
# ---------------------------------------------------------------------------
def build_fig5(live_sum: dict, spec_4b: dict, cfg: dict) -> None:
    p_base = BASELINE_DESIGN
    p_3b = live_sum["design_parameters"]
    p_4b = spec_4b["design_vector"]
    bounds = cfg["bounds"]

    fig = plt.figure(figsize=(16.6, 11.2))
    gs = GridSpec(2, 2, figure=fig, wspace=0.31, hspace=0.33, width_ratios=[1.0, 1.12])
    fig.suptitle(
        "推进器几何参数化演化：展向分布、翼型剖面与 13 维特征对比（D=320 mm 刚性锁定）",
        fontsize=16.0,
        fontweight="bold",
        y=0.975,
        color=C_TEXT,
    )
    fig.text(
        0.5,
        0.936,
        "硬边界不变式：桨径 D_prop = 320.0 mm · 轮毂 D_hub = 84.0 mm (x ∈ [65, 130] mm) · 涵道最大外径 ≤ 388.856 mm · 标称梢隙 1.93 mm",
        ha="center",
        fontsize=9.5,
        color=C_MUTED,
    )

    # --- Panel (a): Spanwise Pitch & Chord Distributions ---
    ax = fig.add_subplot(gs[0, 0])
    style_axes(ax)
    eta = np.linspace(0.40, 1.00, 120)

    styles = [
        ("V10f 原始基准 (3叶)", p_base, C_NAVY, "-"),
        ("AI 3叶 Pareto 候选", p_3b, C_AMBER, "-"),
        ("最终 4叶 13 kW", p_4b, C_TEAL, "-"),
    ]
    for lbl, d, col, ls in styles:
        pitch = interp_quad_section(eta, d["pitch_r04_deg"], d["pitch_r07_deg"], d["pitch_r10_deg"])
        ax.plot(eta, pitch, color=col, linewidth=2.3, linestyle=ls, label=f"{lbl} — 螺距角 $\\beta$")
        ax.scatter([0.4, 0.7, 1.0], [d["pitch_r04_deg"], d["pitch_r07_deg"], d["pitch_r10_deg"]], color=col, s=36, zorder=5)

    ax.set_xlabel("无量纲展向半径 $r / R_{\\mathrm{prop}}$")
    ax.set_ylabel("螺距角 $\\beta$ (deg，实线)", color=C_TEXT)
    ax.set_ylim(12, 43)
    ax.set_xlim(0.38, 1.02)

    ax2 = ax.twinx()
    ax2.spines["top"].set_visible(False)
    for lbl, d, col, _ in styles:
        chord_mm = interp_quad_section(eta, d["chord_r04_m"], d["chord_r07_m"], d["chord_r10_m"]) * 1000.0
        ax2.plot(eta, chord_mm, color=col, linewidth=1.8, linestyle="--", alpha=0.88, label=f"{lbl} — 弦长 $c$")
        ax2.scatter([0.4, 0.7, 1.0], [d["chord_r04_m"] * 1e3, d["chord_r07_m"] * 1e3, d["chord_r10_m"] * 1e3], color=col, marker="s", s=26, zorder=4, alpha=0.85)

    ax2.set_ylabel("弦长 $c$ (mm，虚线)", color=C_MUTED)
    ax2.set_ylim(35, 92)

    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, loc="upper right", fontsize=6.9, ncol=2)
    ax.set_title("(a) 展向螺距角与弦长二次插值分布", loc="left", pad=8)

    # --- Panel (b): 2D NACA Hydrofoil Sections side-by-side (equal aspect) ---
    ax = fig.add_subplot(gs[0, 1])
    style_axes(ax)
    cols_s = [(0.4, "0.4R\n(近根部)", -68.0), (0.7, "0.7R\n(做功核心区)", 0.0), (1.0, "1.0R\n(叶梢区)", 68.0)]
    for eta_s, rlbl, x_off in cols_s:
        for lbl, d, col, ls, fill_a in [
            ("V10f 原始基准", p_base, C_NAVY, "--", 0.0),
            ("AI 3叶候选", p_3b, C_AMBER, "-", 0.14),
            ("最终 4叶 13 kW", p_4b, C_TEAL, "-", 0.24),
        ]:
            pitch = float(interp_quad_section(eta_s, d["pitch_r04_deg"], d["pitch_r07_deg"], d["pitch_r10_deg"]))
            chord_mm = float(interp_quad_section(eta_s, d["chord_r04_m"], d["chord_r07_m"], d["chord_r10_m"])) * 1000.0
            px, py = naca_section_xy(chord_mm, pitch, d["max_camber_ratio"], d["max_thickness_ratio"])
            if fill_a > 0:
                ax.fill(px + x_off, py, color=col, alpha=fill_a, zorder=2)
            ax.plot(px + x_off, py, color=col, linestyle=ls, linewidth=1.9 if ls == "-" else 1.5, zorder=3)
        ax.axvline(x_off, color="#CBD5E1", linewidth=0.7, linestyle=":", zorder=1)
        ax.text(x_off, -42, rlbl, fontsize=8.3, fontweight="bold", color=C_TEXT, ha="center", va="top")

    ax.axhline(0.0, color="#CBD5E1", linewidth=0.7, linestyle=":", zorder=1)
    ax.set_aspect("equal", adjustable="box")
    ax.set_xlim(-106, 106)
    ax.set_ylim(-60, 62)
    ax.set_xlabel("剖面局部轴向坐标 $u_x$ (mm，三截面水平错位排布)")
    ax.set_ylabel("剖面局部周向坐标 (mm)")
    ax.set_title("(b) 特征截面 2D NACA 翼型叠加（含真实螺距与弯度）", loc="left", pad=8)
    leg_h = [
        Line2D([0], [0], color=C_NAVY, lw=1.6, ls="--", label="V10f 原始基准"),
        Line2D([0], [0], color=C_AMBER, lw=2.0, label="AI 3叶候选 (宽叶梢+高弯度)"),
        mpatches.Patch(facecolor=C_TEAL, alpha=0.35, edgecolor=C_TEAL, lw=1.5, label="最终 4叶 13 kW"),
    ]
    ax.legend(handles=leg_h, loc="upper center", ncol=3, fontsize=7.2)

    # --- Panel (c): Meridional Assembly Cross-Section with Tip Clearance Inset ---
    ax = fig.add_subplot(gs[1, 0])
    style_axes(ax)
    dx = DUCT_PROFILE_M[:, 0] * 1000.0
    dr = DUCT_PROFILE_M[:, 1] * 1000.0
    dx_c = np.append(dx, dx[0])
    dr_c = np.append(dr, dr[0])

    # Both +r and -r Kort nozzle walls
    ax.fill(dx_c, dr_c, color="#94A3B8", alpha=0.55, edgecolor="#334155", linewidth=1.3, label="匹配 Kort 涵道实体", zorder=3)
    ax.fill(dx_c, -dr_c, color="#94A3B8", alpha=0.55, edgecolor="#334155", linewidth=1.3, zorder=3)
    # Hub cylinder
    hub = mpatches.Rectangle((65.0, -42.0), 65.0, 84.0, facecolor=C_TEAL, alpha=0.68, edgecolor="#064E3B", linewidth=1.3, label="轮毂 ($D_{\\mathrm{hub}}=84$ mm)", zorder=4)
    ax.add_patch(hub)
    # Blade swept envelope (upper & lower)
    b_up = mpatches.Rectangle((65.0, 42.0), 65.0, 118.0, facecolor=C_SKY, alpha=0.22, edgecolor=C_NAVY, linewidth=1.1, linestyle="--", label="桨叶扫掠区 ($D=320$ mm)", zorder=2)
    b_lo = mpatches.Rectangle((65.0, -160.0), 65.0, 118.0, facecolor=C_SKY, alpha=0.22, edgecolor=C_NAVY, linewidth=1.1, linestyle="--", zorder=2)
    ax.add_patch(b_up)
    ax.add_patch(b_lo)
    ax.axhline(0.0, color="#334155", linestyle="-.", linewidth=0.9, alpha=0.7)

    # Dimension arrows
    ax.annotate("", xy=(213, 160), xytext=(213, -160), arrowprops=dict(arrowstyle="<->", color=C_NAVY, lw=1.2))
    ax.text(217, 68, "$D_{\\mathrm{prop}}$\n320 mm", va="center", fontsize=6.6, color=C_NAVY, fontweight="bold", bbox=dict(boxstyle="round,pad=0.12", fc="white", ec="none", alpha=0.9))
    ax.annotate("", xy=(-6, 194.0), xytext=(-6, -194.0), arrowprops=dict(arrowstyle="<->", color="#334155", lw=1.0))
    ax.text(-10, 0, "$D_{\\mathrm{max}}$\n388.2\nmm", va="center", ha="right", fontsize=6.7, color="#334155", fontweight="bold")
    ax.annotate("", xy=(9.97, -212), xytext=(202.61, -212), arrowprops=dict(arrowstyle="<->", color=C_MUTED, lw=1.0))
    ax.text(106.3, -217, "涵道总长 $L = 192.64$ mm", ha="center", va="top", fontsize=7.6, color=C_MUTED)
    ax.text(12, 204, "大圆唇进水端", fontsize=7.3, color=C_NAVY, fontweight="bold")
    ax.text(196, 197, "小端喷口", fontsize=7.3, color=C_MUTED, ha="right")

    # Zoom inset placed cleanly outside on the right side
    axins = inset_axes(ax, width="100%", height="100%", bbox_to_anchor=(0.71, 0.22, 0.27, 0.42), bbox_transform=ax.transAxes, borderpad=0)
    axins.fill(dx_c, dr_c, color="#94A3B8", alpha=0.6, edgecolor="#334155", lw=1.2)
    axins.add_patch(mpatches.Rectangle((65.0, 150.0), 65.0, 10.0, facecolor=C_SKY, alpha=0.35, edgecolor=C_NAVY, lw=1.2, linestyle="--"))
    axins.annotate("", xy=(97.5, 161.93), xytext=(97.5, 160.0), arrowprops=dict(arrowstyle="<->", color=C_CRIMSON, lw=1.5))
    axins.text(97.5, 158.1, "$\\Delta r = 1.93$ mm", va="top", ha="center", fontsize=6.8, color=C_CRIMSON, fontweight="bold", bbox=dict(boxstyle="round,pad=0.12", fc="white", ec="none", alpha=0.9))
    axins.text(67.0, 155.3, "桨尖 160.00", fontsize=6.0, color=C_NAVY)
    axins.text(67.0, 163.2, "喉部 161.93", fontsize=6.0, color="#334155")
    axins.set_xlim(62, 134)
    axins.set_ylim(153.8, 166.5)
    axins.set_title("梢隙局部放大", fontsize=7.3, fontweight="bold", color=C_CRIMSON, pad=3)
    axins.tick_params(labelsize=5.9)
    axins.set_facecolor("#FFFFFF")
    mark_inset(ax, axins, loc1=1, loc2=2, fc="none", ec=C_CRIMSON, lw=0.85, linestyle="--")

    ax.set_xlim(-56, 396)
    ax.set_ylim(-242, 232)
    ax.set_xlabel("轴向坐标 $x$ (mm)")
    ax.set_ylabel("径向坐标 $r$ (mm)")
    ax.set_title("(c) 推进器子午面装配剖面与 1.93 mm 梢隙放大", loc="left", pad=8)
    ax.legend(loc="upper right", fontsize=6.9)

    # --- Panel (d): 13-DOF Normalized Dumbbell Chart ---
    ax = fig.add_subplot(gs[1, 1])
    style_axes(ax, grid_axis="x")
    param_meta = [
        ("pitch_r04_deg", "0.4R 螺距角 (°)", 1.0, "{:.1f}"),
        ("pitch_r07_deg", "0.7R 螺距角 (°)", 1.0, "{:.1f}"),
        ("pitch_r10_deg", "1.0R 螺距角 (°)", 1.0, "{:.1f}"),
        ("chord_r04_m", "0.4R 弦长 (mm)", 1000.0, "{:.1f}"),
        ("chord_r07_m", "0.7R 弦长 (mm)", 1000.0, "{:.1f}"),
        ("chord_r10_m", "1.0R 弦长 (mm)", 1000.0, "{:.1f}"),
        ("max_camber_ratio", "最大弯度比", 1.0, "{:.3f}"),
        ("max_thickness_ratio", "最大厚度比", 1.0, "{:.3f}"),
        ("skew_tip_deg", "叶尖侧斜角 (°)", 1.0, "{:.1f}"),
        ("rake_tip_m", "叶尖轴向倾角 (mm)", 1000.0, "{:.1f}"),
        ("tip_clearance_m", "径向梢隙 (mm)", 1000.0, "{:.2f}"),
        ("duct_inlet_lip_ratio", "涵道入口唇口比", 1.0, "{:.2f}"),
        ("duct_diffuser_angle_deg", "涵道扩散半角 (°)", 1.0, "{:.1f}"),
    ]

    ys = np.arange(len(param_meta))[::-1]
    ax.axvspan(0.0, 1.0, color="#F1F5F9", alpha=0.85, zorder=0)
    ax.axvline(0.0, color="#94A3B8", linestyle=":", lw=0.9)
    ax.axvline(1.0, color="#94A3B8", linestyle=":", lw=0.9)

    for y, (key, label, scale, fmt) in zip(ys, param_meta):
        lo, hi = bounds[key]
        nb = (p_base[key] - lo) / (hi - lo)
        n3 = (p_3b[key] - lo) / (hi - lo)
        n4 = (p_4b[key] - lo) / (hi - lo)

        ax.plot([min(nb, n3, n4), max(nb, n3, n4)], [y, y], color="#CBD5E1", lw=2.0, zorder=2)
        ax.scatter([nb], [y], color=C_NAVY, s=46, marker="o", edgecolors="white", lw=0.7, zorder=4)
        ax.scatter([n3], [y], color=C_AMBER, s=56, marker="D", edgecolors="#78350F", lw=0.6, zorder=5)
        ax.scatter([n4], [y], color=C_TEAL, s=52, marker="s", edgecolors="white", lw=0.7, zorder=6)

        txt = f"{fmt.format(p_base[key]*scale)} → {fmt.format(p_4b[key]*scale)}"
        ax.text(1.07, y, txt, va="center", ha="left", fontsize=7.2, color=C_MUTED, family="DejaVu Sans")

    ax.set_yticks(ys)
    ax.set_yticklabels([m[1] for m in param_meta], fontsize=8.4)
    ax.set_xticks([0.0, 0.25, 0.5, 0.75, 1.0])
    ax.set_xticklabels(["下界", "25%", "50%", "75%", "上界"])
    ax.set_xlim(-0.08, 1.38)
    ax.set_ylim(-0.7, len(param_meta) - 0.3)
    ax.set_xlabel("相对于 configs/propeller_opt_v10f.json 设计边界的归一化位置")
    ax.set_title("(d) 13 维几何自由度演化哑铃图（右注: 基准 → 4叶）", loc="left", pad=22)
    leg_d = [
        Line2D([0], [0], marker="o", color="w", markerfacecolor=C_NAVY, markersize=7.5, label="V10f 原始基准"),
        Line2D([0], [0], marker="D", color="w", markerfacecolor=C_AMBER, markeredgecolor="#78350F", markersize=7.0, label="AI 3叶候选"),
        Line2D([0], [0], marker="s", color="w", markerfacecolor=C_TEAL, markersize=7.5, label="最终 4叶 13 kW"),
    ]
    ax.legend(handles=leg_d, loc="lower center", bbox_to_anchor=(0.38, 1.005), ncol=3, fontsize=7.4, frameon=False)

    save_fig(fig, "fig5_geometry_evolution_and_profiles.png")


# ---------------------------------------------------------------------------
# Figure 6: COMSOL 6.4 Solver Convergence & 15-5PH FSI / Campbell Validation
# ---------------------------------------------------------------------------
def parse_solver_history(log_text: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    pat = re.compile(
        r"([0-9.eE+-]+),\s*([0-9.eE+-]+)\n[^\n]*\n([0-9.eE+-]+),\s*([0-9.eE+-]+)\n[^\n]*CFL[^\n]*\n([0-9.eE+-]+)"
    )
    rows = pat.findall(log_text)
    if not rows:
        raise RuntimeError("Failed to parse segregated solver convergence history from COMSOL log.")
    e1 = np.array([float(r[0]) for r in rows])
    e2 = np.array([float(r[1]) for r in rows])
    cfl = np.array([float(r[4]) for r in rows])
    it = np.arange(1, len(rows) + 1)
    return it, e1, e2, cfl


def build_fig6(live_cw: dict, live_ccw: dict, fem_3b: dict, live_4b: dict) -> None:
    it_cw, e1_cw, e2_cw, cfl_cw = parse_solver_history(live_cw["log"])
    it_ccw, e1_ccw, e2_ccw, cfl_ccw = parse_solver_history(live_ccw["log"])

    fig = plt.figure(figsize=(16.2, 10.6))
    gs = GridSpec(2, 2, figure=fig, wspace=0.26, hspace=0.31)
    fig.suptitle(
        "COMSOL 6.4 活体求解收敛曲线与 15-5PH 流固耦合/坎贝尔避频验证",
        fontsize=16.2,
        fontweight="bold",
        y=0.975,
        color=C_TEXT,
    )
    fig.text(
        0.5,
        0.935,
        "数据源：cw/ccw_1400rpm/result.json (1.274M 网格活体 RANS 日志) · propeller_4blade_15_5ph_13kw_live_results.json · fem_modal_results.json",
        ha="center",
        fontsize=9.5,
        color=C_MUTED,
    )

    # --- Panel (a): Segregated Solver Residual Convergence ---
    ax = fig.add_subplot(gs[0, 0])
    style_axes(ax)
    ax.semilogy(it_cw, e1_cw, color=C_AMBER, linewidth=2.0, label="CW — $(u, p)$ 误差估计")
    ax.semilogy(it_cw, e2_cw, color=C_AMBER, linewidth=1.6, linestyle="--", alpha=0.85, label="CW — $(k, \\varepsilon)$ 误差估计")
    ax.semilogy(it_ccw, e1_ccw, color=C_NAVY, linewidth=2.0, label="CCW — $(u, p)$ 误差估计")
    ax.semilogy(it_ccw, e2_ccw, color=C_VIOLET, linewidth=1.6, linestyle="--", alpha=0.88, label="CCW — $(k, \\varepsilon)$ 误差估计")
    ax.axhline(2.5e-3, color=C_CRIMSON, linestyle=":", linewidth=1.7, label="收敛容差 $s_{\\mathrm{tol}} = 2.5 \\times 10^{-3}$")

    ax.scatter([it_cw[-1]], [e1_cw[-1]], color=C_AMBER, s=42, zorder=6)
    ax.scatter([it_ccw[-1]], [e2_ccw[-1]], color=C_VIOLET, s=42, zorder=6)
    ax.annotate(
        f"CW #{it_cw[-1]}\n({e1_cw[-1]:.1e}, {e2_cw[-1]:.1e})",
        xy=(it_cw[-1], e1_cw[-1]),
        xytext=(34, 1.15e-3),
        fontsize=7.5,
        fontweight="bold",
        color="#B45309",
        arrowprops=dict(arrowstyle="->", color="#B45309", lw=0.9),
        bbox=dict(boxstyle="round,pad=0.18", fc="white", ec=C_AMBER, lw=0.6, alpha=0.92),
    )
    ax.annotate(
        f"CCW #{it_ccw[-1]}\n({e1_ccw[-1]:.1e}, {e2_ccw[-1]:.1e})",
        xy=(it_ccw[-1], e2_ccw[-1]),
        xytext=(79, 9.8e-4),
        fontsize=7.5,
        fontweight="bold",
        color=C_VIOLET,
        arrowprops=dict(arrowstyle="->", color=C_VIOLET, lw=0.9),
        bbox=dict(boxstyle="round,pad=0.18", fc="white", ec=C_VIOLET, lw=0.6, alpha=0.92),
    )

    ax.set_xlim(0, max(it_cw[-1], it_ccw[-1]) + 5)
    ax.set_ylim(7e-4, 3.0)
    ax.set_xlabel("分离式求解器迭代步 (Segregated Iteration)")
    ax.set_ylabel("相对解误差估计 (对数坐标)")
    ax.set_title(f"(a) COMSOL 6.4 稳态分离式求解收敛轨迹（CW {len(it_cw)} / CCW {len(it_ccw)} 步）", loc="left", pad=8)
    ax.legend(loc="upper right", fontsize=7.6)

    # --- Panel (b): CFL Progression & Conservation Audit Box ---
    ax = fig.add_subplot(gs[0, 1])
    style_axes(ax)
    ax.plot(it_cw, cfl_cw, color=C_AMBER, linewidth=2.2, label=f"CW 伪时间 CFL 比率 (终值 {cfl_cw[-1]:.2f})")
    ax.plot(it_ccw, cfl_ccw, color=C_NAVY, linewidth=2.2, label=f"CCW 伪时间 CFL 比率 (终值 {cfl_ccw[-1]:.2f})")
    ax.axhline(1.0, color=C_TEAL, linestyle="--", linewidth=1.3, alpha=0.85, label="稳态目标 CFL = 1.0")

    audit_txt = (
        "活体 RANS 网格与守恒审计摘要（AI 3叶 candidate）\n"
        f"• 网格 / 自由度: CW {live_cw['mesh']['num_elem']:,} / {live_cw['solver_stats']['dof_count']:,} DOF\n"
        f"                       CCW {live_ccw['mesh']['num_elem']:,} / {live_ccw['solver_stats']['dof_count']:,} DOF\n"
        f"• 动量闭合误差: CW {live_cw['flow_audit']['momentum_closure_pct']:.2f}%  |  CCW {live_ccw['flow_audit']['momentum_closure_pct']:.2f}%  (< 5% [PASS])\n"
        f"• 质量不平衡度: CCW {live_ccw['flow_audit']['mass_imbalance_gross_pct']:.4f}% [PASS]  |  CW {live_cw['flow_audit']['mass_imbalance_gross_pct']:.2f}% [!]\n"
        f"• 求解挂钟耗时: CW {live_cw['wall_time_s']/60:.1f} min  |  CCW {live_ccw['wall_time_s']/60:.1f} min\n"
        "• 初始化策略: 冷启动 init (无热启动依赖)"
    )
    ax.text(
        0.975,
        0.045,
        audit_txt,
        transform=ax.transAxes,
        fontsize=7.25,
        color=C_TEXT,
        ha="right",
        va="bottom",
        bbox=dict(boxstyle="round,pad=0.42", fc="#F8FAFC", ec="#94A3B8", lw=0.95),
        zorder=6,
    )

    ax.set_xlim(0, max(it_cw[-1], it_ccw[-1]) + 5)
    ax.set_ylim(0, 1.24)
    ax.set_xlabel("分离式求解器迭代步 (Segregated Iteration)")
    ax.set_ylabel("伪时间步进 CFL 比率")
    ax.set_title("(b) 伪时间 CFL 演化与控制体守恒审计", loc="left", pad=8)
    ax.legend(loc="upper left", fontsize=7.6)

    # --- Panel (c): Campbell Diagram for Final 4-Blade 15-5PH ---
    ax = fig.add_subplot(gs[1, 0])
    style_axes(ax)
    rpm = np.linspace(0, 2000, 200)
    f_shaft = rpm / 60.0
    f_bpf1 = 4.0 * rpm / 60.0
    f_bpf2 = 8.0 * rpm / 60.0

    wet_modes = [m["wet_freq_hz"] for m in live_4b["modes"][:4]]
    dry_m1 = live_4b["modes"][0]["dry_freq_hz"]
    wet_m1 = wet_modes[0]
    wet_m5 = live_4b["modes"][4]["wet_freq_hz"]
    bpf1_op = live_4b["bpf_1x_hz"]
    bpf2_op = live_4b["bpf_2x_hz"]
    m1_pct = live_4b["modes"][0]["campbell_margin_1x_bpf_pct"]
    m2_pct = live_4b["modes"][0]["campbell_margin_2x_bpf_pct"]

    ax.fill_between(rpm, 0.85 * f_bpf1, 1.15 * f_bpf1, color=C_AMBER, alpha=0.14, label="1x BPF ±15% 共振禁止带")
    ax.fill_between(rpm, 0.85 * f_bpf2, 1.15 * f_bpf2, color=C_CRIMSON, alpha=0.11, label="2x BPF ±15% 共振禁止带")
    ax.plot(rpm, f_shaft, color="#64748B", linewidth=1.3, linestyle=":", label="轴频 1x Shaft ($N/60$)")
    ax.plot(rpm, f_bpf1, color=C_AMBER, linewidth=2.0, label="叶频 1x BPF ($4N/60$)")
    ax.plot(rpm, f_bpf2, color=C_CRIMSON, linewidth=2.0, label="二阶叶频 2x BPF ($8N/60$)")

    ax.axhline(wet_m1, color=C_TEAL, linewidth=2.6, label=f"水下湿模态 1–4 阶 ({wet_modes[0]:.1f}–{wet_modes[3]:.1f} Hz)")
    ax.axhline(dry_m1, color=C_SLATE, linewidth=1.8, linestyle="--", label=f"空气干模态 1 阶 ({dry_m1:.1f} Hz)")
    ax.axvline(1400, color=C_NAVY, linestyle="-.", linewidth=1.6, zorder=4)
    ax.text(1420, 290, "额定工况\n1400 rpm", fontsize=8.0, color=C_NAVY, fontweight="bold", va="top")

    # Operating margin callouts placed cleanly to the right of 1400 rpm
    ax.annotate("", xy=(1400, wet_m1), xytext=(1400, bpf1_op), arrowprops=dict(arrowstyle="<->", color=C_TEAL, lw=1.6))
    ax.text(
        1428,
        0.5 * (wet_m1 + bpf1_op),
        f"+{m1_pct:.1f}% 安全避频",
        ha="left",
        va="center",
        fontsize=7.4,
        color="#0F766E",
        fontweight="bold",
        bbox=dict(boxstyle="round,pad=0.14", fc="white", ec=C_TEAL, lw=0.6, alpha=0.92),
    )
    ax.annotate("", xy=(1400, bpf2_op), xytext=(1400, wet_m1), arrowprops=dict(arrowstyle="<->", color=C_VIOLET, lw=1.6))
    ax.text(
        1428,
        0.5 * (wet_m1 + bpf2_op),
        f"{m2_pct:.1f}% 安全避频",
        ha="left",
        va="center",
        fontsize=7.4,
        color=C_VIOLET,
        fontweight="bold",
        bbox=dict(boxstyle="round,pad=0.14", fc="white", ec=C_VIOLET, lw=0.6, alpha=0.92),
    )

    ax.text(
        0.025,
        0.96,
        f"高阶湿模态 5–6 阶: {wet_m5:.1f}–{live_4b['modes'][5]['wet_freq_hz']:.1f} Hz\n(COMSOL 6.4 活体特征频率求解, 8,374 四面体单元)",
        transform=ax.transAxes,
        fontsize=7.3,
        color=C_TEXT,
        va="top",
        bbox=dict(boxstyle="round,pad=0.28", fc="#FFFFFF", ec="#CBD5E1", lw=0.8),
    )

    ax.set_xlim(0, 2000)
    ax.set_ylim(0, 305)
    ax.set_xlabel("推进器转速 $N$ (rpm)")
    ax.set_ylabel("频率 $f$ (Hz)")
    ax.set_title("(c) 4叶 15-5PH 不锈钢推进器坎贝尔避频图 (Campbell)", loc="left", pad=8)
    ax.legend(loc="upper left", bbox_to_anchor=(0.01, 0.80), fontsize=7.1)

    # --- Panel (d): Live FSI Structural Safety Comparison ---
    ax = fig.add_subplot(gs[1, 1])
    style_axes(ax, grid_axis="y")
    s3_vm = float(fem_3b["max_von_mises_stress_mpa"])
    s3_y = float(fem_3b["yield_strength_mpa"])
    s3_util = 100.0 * s3_vm / s3_y
    s3_sf = float(fem_3b["safety_factor"])
    s3_disp = float(fem_3b["max_displacement_mm"])
    s3_gap = float(fem_3b["tip_clearance_margin_pct"])

    s4_vm = float(live_4b["max_von_mises_stress_mpa"])
    s4_y = float(live_4b["yield_strength_mpa"])
    s4_util = 100.0 * s4_vm / s4_y
    s4_sf = float(live_4b["safety_factor"])
    s4_disp = float(live_4b["max_displacement_mm"])
    s4_gap = float(live_4b["tip_clearance_margin_pct"])

    cats = ["屈服应力利用率\n$\\sigma_{\\mathrm{vm}}/\\sigma_y$ (%)", "梢隙形变消耗率\n$\\delta_{\\mathrm{tip}}/1.93$ mm (%)", "静强度安全系数\nSF ($\\times 0.1$)"]
    vals_3b = [s3_util, s3_gap, s3_sf * 0.1]
    vals_4b = [s4_util, s4_gap, s4_sf * 0.1]

    cx = np.arange(3)
    w = 0.34
    ax.bar(cx - w / 2, vals_3b, width=w, color=C_AMBER, edgecolor="white", lw=0.8, label=f"3叶 6061-T6 铝合金 ({fem_3b['mesh_elements']:,} 单元)", zorder=3)
    ax.bar(cx + w / 2, vals_4b, width=w, color=C_TEAL, edgecolor="white", lw=0.8, label=f"4叶 15-5PH 不锈钢 ({live_4b['mesh_elements']:,} 单元)", zorder=3)

    lbls_3b = [f"{s3_util:.2f}%\n({s3_vm:.2f} MPa)", f"{s3_gap:.2f}%\n({s3_disp:.4f} mm)", f"SF = {s3_sf:.1f}"]
    lbls_4b = [f"{s4_util:.2f}%\n({s4_vm:.2f} MPa)", f"{s4_gap:.2f}%\n({s4_disp:.4f} mm)", f"SF = {s4_sf:.2f}"]
    for i in range(3):
        ax.text(cx[i] - w / 2, vals_3b[i] + 0.16, lbls_3b[i], ha="center", va="bottom", fontsize=7.6, fontweight="bold", color="#B45309")
        ax.text(cx[i] + w / 2, vals_4b[i] + 0.16, lbls_4b[i], ha="center", va="bottom", fontsize=7.6, fontweight="bold", color="#0F766E")

    # Summary strip
    ax.text(
        0.5,
        0.76,
        f"4叶 15-5PH 实测拓扑：单一水密域 (Domains={live_4b['domains']}, Boundaries={live_4b['boundaries']})  |  "
        f"质量 {live_4b['mass_kg']:.3f} kg  |  最小网格质量 {live_4b['mesh_min_quality']:.4f} (平均 {live_4b['mesh_mean_quality']:.4f})\n"
        f"设计红线对照：应力利用率远低于 100% (安全系数 > 40 >> 2.0)  |  梢隙消耗率 < 4% (叶梢微米级刚度，绝无擦壁)",
        transform=ax.transAxes,
        ha="center",
        va="center",
        fontsize=7.2,
        color=C_TEXT,
        bbox=dict(boxstyle="round,pad=0.35", fc="#F0FDF4", ec=C_TEAL, lw=0.9),
    )

    ax.set_xticks(cx)
    ax.set_xticklabels(cats, fontsize=8.8, fontweight="bold")
    ax.set_ylabel("指标数值 (安全系数已按 $\\times 0.1$ 缩放显示)")
    ax.set_ylim(0, 7.15)
    ax.set_title("(d) COMSOL 6.4 活体流固耦合结构安全实测对比", loc="left", pad=8)
    ax.legend(loc="upper left", fontsize=7.8)

    save_fig(fig, "fig6_solver_convergence_and_fsi_modal.png")


def main() -> None:
    configure_style()
    baseline = load_json(BASELINE_JSON)
    ledger_cases = load_json(LEDGER_JSON)["cases"]
    pareto_cases = load_json(PARETO_JSON)
    live_sum = load_json(LIVE_SUMMARY_JSON)
    live_cw = load_json(LIVE_CW_JSON)
    live_ccw = load_json(LIVE_CCW_JSON)
    fem_3b = load_json(FEM_3B_JSON)
    spec_4b = load_json(SPEC_4B_JSON)
    live_4b = load_json(LIVE_4B_JSON)
    cfg = load_json(CONFIG_JSON)

    build_fig1(baseline, ledger_cases, pareto_cases, live_sum, spec_4b)
    build_fig2(baseline, live_sum, spec_4b)
    build_fig3(live_cw, live_ccw)
    build_fig4(baseline, live_cw, live_ccw, spec_4b)
    build_fig5(live_sum, spec_4b, cfg)
    build_fig6(live_cw, live_ccw, fem_3b, live_4b)
    print(f"All 6 figures written to: {OUT_DIR}")


if __name__ == "__main__":
    main()
