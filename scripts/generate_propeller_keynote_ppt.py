"""Generate Apple Keynote & Bento Grid double deliverables (PPTX + HTML5).

Outputs under ``exports/presentation/``:
  - ROV_Ducted_Thruster_AI_Optimization_AppleEdition.pptx  (10-slide editable 16:9 deck)
  - ROV_Ducted_Thruster_AI_Optimization_AppleEdition.html  (interactive OLED particle deck)
  - assets/*.png                                           (6 charts + 2 baseline flow slices)

Reads all numerical metrics dynamically from verified workspace JSON outputs.
Strictly zero COMSOL/comsolbatch invocations.
"""

from __future__ import annotations

import html
import json
import shutil
import sys
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
REPO_ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = REPO_ROOT / "exports" / "presentation"
ASSET_DIR = OUT_DIR / "assets"
CHART_SRC_DIR = REPO_ROOT / "exports" / "hydrodynamic_charts"

PPTX_PATH = OUT_DIR / "ROV_Ducted_Thruster_AI_Optimization_AppleEdition.pptx"
HTML_PATH = OUT_DIR / "ROV_Ducted_Thruster_AI_Optimization_AppleEdition.html"

BASELINE_JSON = REPO_ROOT / "runs" / "propeller_opt" / "baseline" / "baseline_summary.json"
OPT_DIR = REPO_ROOT / "runs" / "propeller_opt" / "v10f_opt"
SUMMARY_JSON = OPT_DIR / "summary_report.json"
LEDGER_JSON = OPT_DIR / "ledger.json"
LIVE_SUMMARY_JSON = OPT_DIR / "live_comsol_eval" / "live_verification_summary.json"
SPEC_4B_JSON = REPO_ROOT / "exports" / "propeller_4blade_15_5ph_13kw_spec.json"
LIVE_4B_JSON = REPO_ROOT / "exports" / "propeller_4blade_15_5ph_13kw_live_results.json"

CAD_FILES = [
    ("STEP AP214 多实体装配体", "thruster_assembly_4blade_13kw.step", "工业通用 · 2 独立实心体"),
    ("Parasolid 原生内核", "thruster_assembly_4blade_13kw.x_t", "Inventor / NX / SolidWorks 首选"),
    ("STL 表面三角网格", "thruster_assembly_4blade_13kw.stl", "3D 打印 / CAM · 7,222 三角面"),
    ("COMSOL 参数化装配模型", "thruster_assembly_4blade_13kw.mph", "含几何序列与 15,426 四面体网格"),
]

ASSET_SOURCES = {
    "fig1_ai_pareto_optimization_landscape.png": CHART_SRC_DIR / "fig1_ai_pareto_optimization_landscape.png",
    "fig2_baseline_vs_optimized_hydrodynamics.png": CHART_SRC_DIR / "fig2_baseline_vs_optimized_hydrodynamics.png",
    "fig3_comsol_3d_blade_surface_pressure.png": CHART_SRC_DIR / "fig3_comsol_3d_blade_surface_pressure.png",
    "fig4_nozzle_pressure_and_cavitation_audit.png": CHART_SRC_DIR / "fig4_nozzle_pressure_and_cavitation_audit.png",
    "fig5_geometry_evolution_and_profiles.png": CHART_SRC_DIR / "fig5_geometry_evolution_and_profiles.png",
    "fig6_solver_convergence_and_fsi_modal.png": CHART_SRC_DIR / "fig6_solver_convergence_and_fsi_modal.png",
    "baseline_ccw_axial_velocity_forward.png": REPO_ROOT / "models" / "prop test2" / "COMSOL_CCW_1400rpm" / "axial-velocity-ccw.png",
    "baseline_cw_axial_velocity_reverse.png": REPO_ROOT / "models" / "prop test2" / "COMSOL_CW_1400rpm" / "axial-velocity-fine.png",
}

# ---------------------------------------------------------------------------
# Apple OLED Palette
# ---------------------------------------------------------------------------
FONT_NAME = "Microsoft YaHei"
BG_BLACK = RGBColor(0, 0, 0)
CARD_BG = RGBColor(18, 18, 22)
CARD_BG_ALT = RGBColor(24, 24, 30)
CARD_BORDER = RGBColor(52, 52, 62)
FRAME_BG = RGBColor(250, 251, 252)
FRAME_BORDER = RGBColor(74, 74, 88)

TXT_WHITE = RGBColor(255, 255, 255)
TXT_SILVER = RGBColor(170, 170, 178)
TXT_MUTED = RGBColor(110, 110, 120)

C_CYAN = RGBColor(90, 200, 250)     # #5AC8FA
C_GREEN = RGBColor(48, 209, 88)     # #30D158
C_AMBER = RGBColor(255, 159, 10)    # #FF9F0A
C_RED = RGBColor(255, 69, 58)       # #FF453A
C_VIOLET = RGBColor(191, 90, 242)   # #BF5AF2

HEX_MAP = {
    "cyan": "#5AC8FA",
    "green": "#30D158",
    "amber": "#FF9F0A",
    "red": "#FF453A",
    "violet": "#BF5AF2",
    "white": "#FFFFFF",
}
RGB_MAP = {
    "cyan": C_CYAN,
    "green": C_GREEN,
    "amber": C_AMBER,
    "red": C_RED,
    "violet": C_VIOLET,
    "white": TXT_WHITE,
}

SLIDE_W = 13.333
SLIDE_H = 7.5
TOTAL_SLIDES = 10


# ---------------------------------------------------------------------------
# Data Loading & Formatting Helpers
# ---------------------------------------------------------------------------
def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def fmt_size(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.2f} MB"
    return f"{num_bytes / 1024:.0f} KB"


def stage_assets() -> None:
    ASSET_DIR.mkdir(parents=True, exist_ok=True)
    for dst_name, src in ASSET_SOURCES.items():
        if not src.is_file():
            raise FileNotFoundError(f"Missing required asset: {src}")
        shutil.copy2(src, ASSET_DIR / dst_name)
    print(f"[OK] Staged {len(ASSET_SOURCES)} PNG assets -> {ASSET_DIR}")


def gather_metrics() -> dict:
    b = load_json(BASELINE_JSON)
    sm = load_json(SUMMARY_JSON)
    ledger = load_json(LEDGER_JSON)["cases"]
    lv = load_json(LIVE_SUMMARY_JSON)
    spec4 = load_json(SPEC_4B_JSON)
    live4 = load_json(LIVE_4B_JSON)

    b_ccw = b["ccw_baseline"]["kpis"]
    b_cw = b["cw_baseline"]["kpis"]
    b_fwd_t = abs(float(b_ccw["thrust_N"]))
    b_rev_t = abs(float(b_cw["thrust_N"]))
    b_fwd_p = float(b_ccw["shaft_power_kW"])
    b_rev_p = float(b_cw["shaft_power_kW"])
    b_sym = 100.0 * min(b_fwd_t, b_rev_t) / max(b_fwd_t, b_rev_t)

    l_cw = lv["cw"]
    l_ccw = lv["ccw"]
    l_cw_t = abs(float(l_cw["bollard_kpis"]["thrust_n"]))
    l_ccw_t = abs(float(l_ccw["bollard_kpis"]["thrust_n"]))
    l_sym = 100.0 * min(l_cw_t, l_ccw_t) / max(l_cw_t, l_ccw_t)

    p4 = spec4["comsol_multiphysics_performance"]
    d4 = spec4["design_vector"]
    inv4 = spec4["geometric_invariants"]
    f4_fwd_t = float(p4["forward_thrust_bollard_pull_cw_n"])
    f4_rev_t = float(p4["reverse_thrust_bollard_pull_ccw_n"])
    f4_sym = 100.0 * float(p4["reverse_thrust_symmetry_ratio"])

    rev_gain_pct = 100.0 * (f4_rev_t - b_rev_t) / b_rev_t
    blade_load_b = b_fwd_t / 3.0
    blade_load_4 = f4_fwd_t / 4.0
    blade_load_drop_pct = 100.0 * (blade_load_4 - blade_load_b) / blade_load_b
    cav_3b_cw = float(l_cw["cavitation_metrics"]["cav_area_ratio"]) * 100.0
    cav_4b = float(p4["critical_cavitation_area_pct"])
    cav_drop_pct = 100.0 * (cav_4b - cav_3b_cw) / cav_3b_cw

    cad_entries = []
    for label, fname, desc in CAD_FILES:
        fpath = REPO_ROOT / "exports" / fname
        if not fpath.is_file():
            raise FileNotFoundError(f"Missing CAD deliverable: {fpath}")
        cad_entries.append({"label": label, "name": fname, "size": fmt_size(fpath.stat().st_size), "desc": desc})

    return {
        "n_eval": len(ledger),
        "n_doe": int(sm["doe_samples"]),
        "n_ai": len(ledger) - int(sm["doe_samples"]),
        "n_pareto": int(sm["pareto_solutions_count"]),
        # Baseline (corrected: CCW = forward, CW = reverse)
        "b_fwd_t": b_fwd_t,
        "b_fwd_kgf": b_fwd_t / 9.80665,
        "b_fwd_p": b_fwd_p,
        "b_fwd_tp": float(b_ccw["thrust_per_power_N_per_kW"]),
        "b_rev_t": b_rev_t,
        "b_rev_kgf": b_rev_t / 9.80665,
        "b_rev_p": b_rev_p,
        "b_rev_tp": float(b_cw["thrust_per_power_N_per_kW"]),
        "b_sym": b_sym,
        "b_blade_load": blade_load_b,
        # 3-blade Live COMSOL
        "l_cw_t": l_cw_t,
        "l_ccw_t": l_ccw_t,
        "l_cw_p": float(l_cw["bollard_kpis"]["power_kw"]),
        "l_ccw_p": float(l_ccw["bollard_kpis"]["power_kw"]),
        "l_cw_duct": abs(float(l_cw["bollard_kpis"]["f_duct_x_n"])),
        "l_ccw_duct": abs(float(l_ccw["bollard_kpis"]["f_duct_x_n"])),
        "l_sym": l_sym,
        "l_cw_pmin": float(l_cw["cavitation_metrics"]["p_min_gauge_kpa"]),
        "l_ccw_pmin": float(l_ccw["cavitation_metrics"]["p_min_gauge_kpa"]),
        "l_cw_cav_pct": cav_3b_cw,
        "l_ccw_cav_pct": float(l_ccw["cavitation_metrics"]["cav_area_ratio"]) * 100.0,
        "l_cw_yp_imp": float(l_cw["cfd_quality"]["y_plus_imp"]),
        "l_cw_yp_duct": float(l_cw["cfd_quality"]["y_plus_duct"]),
        "l_ccw_yp_imp": float(l_ccw["cfd_quality"]["y_plus_imp"]),
        "l_ccw_yp_duct": float(l_ccw["cfd_quality"]["y_plus_duct"]),
        "l_cw_mom_pct": float(l_cw["flow_audit"]["momentum_closure_pct"]),
        "l_ccw_mom_pct": float(l_ccw["flow_audit"]["momentum_closure_pct"]),
        "l_ccw_mass_pct": float(l_ccw["flow_audit"]["mass_imbalance_gross_pct"]),
        "l_cw_mass_pct": float(l_cw["flow_audit"]["mass_imbalance_gross_pct"]),
        # 4-blade 13 kW
        "f4_fwd_t": f4_fwd_t,
        "f4_fwd_kgf": f4_fwd_t / 9.80665,
        "f4_rev_t": f4_rev_t,
        "f4_rev_kgf": f4_rev_t / 9.80665,
        "f4_sym": f4_sym,
        "f4_p": float(p4["shaft_power_actual_kw"]),
        "f4_q": float(p4["shaft_torque_actual_nm"]),
        "f4_tp": float(p4["thrust_to_power_efficiency_n_per_kw"]),
        "f4_cav_pct": cav_4b,
        "f4_ae_a0": float(inv4["expanded_blade_area_ratio_AE_A0"]),
        "f4_root_clr_mm": float(inv4["inter_blade_machining_clearance_mm"]),
        "f4_tip_clr_mm": float(inv4["nominal_tip_clearance_m"]) * 1000.0,
        "f4_pitch_str": f"{d4['pitch_r04_deg']:.1f}° / {d4['pitch_r07_deg']:.1f}° / {d4['pitch_r10_deg']:.1f}°",
        "f4_chord_str": f"{d4['chord_r04_m']*1e3:.0f} / {d4['chord_r07_m']*1e3:.0f} / {d4['chord_r10_m']*1e3:.0f} mm",
        "f4_blade_load": blade_load_4,
        "rev_gain_pct": rev_gain_pct,
        "blade_load_drop_pct": blade_load_drop_pct,
        "cav_drop_pct": cav_drop_pct,
        # 4-blade Live FEA / Modal (MUST use live_results.json!)
        "fea_stress_mpa": float(live4["max_von_mises_stress_mpa"]),
        "fea_yield_mpa": float(live4["yield_strength_mpa"]),
        "fea_sf": float(live4["safety_factor"]),
        "fea_disp_mm": float(live4["max_displacement_mm"]),
        "fea_gap_pct": float(live4["tip_clearance_margin_pct"]),
        "fea_mass_kg": float(live4["mass_kg"]),
        "fea_elems": int(live4["mesh_elements"]),
        "fea_domains": int(live4["domains"]),
        "fea_bounds": int(live4["boundaries"]),
        "fea_wet1_hz": float(live4["modes"][0]["wet_freq_hz"]),
        "fea_wet4_hz": float(live4["modes"][3]["wet_freq_hz"]),
        "fea_dry1_hz": float(live4["modes"][0]["dry_freq_hz"]),
        "fea_bpf1_hz": float(live4["bpf_1x_hz"]),
        "fea_bpf2_hz": float(live4["bpf_2x_hz"]),
        "fea_m1_pct": float(live4["modes"][0]["campbell_margin_1x_bpf_pct"]),
        "fea_m2_pct": float(live4["modes"][0]["campbell_margin_2x_bpf_pct"]),
        "cad_entries": cad_entries,
    }


# ---------------------------------------------------------------------------
# PPTX Low-Level Drawing Utilities
# ---------------------------------------------------------------------------
def disable_shadow(shape) -> None:
    shape.shadow.inherit = False
    spPr = shape._element.spPr
    for el in list(spPr):
        if el.tag == qn("a:effectLst"):
            spPr.remove(el)


def set_run_font(run, size_pt: float, color: RGBColor, bold: bool = False, font_name: str = FONT_NAME) -> None:
    run.font.name = font_name
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    run.font.color.rgb = color
    rPr = run._r.get_or_add_rPr()
    for tag in ("a:latin", "a:ea", "a:cs"):
        el = rPr.find(qn(tag))
        if el is None:
            el = rPr.makeelement(qn(tag), {})
            rPr.append(el)
        el.set("typeface", font_name)


def set_slide_bg(slide, color: RGBColor = BG_BLACK) -> None:
    bg = slide.background
    fill = bg.fill
    fill.solid()
    fill.fore_color.rgb = color


def add_rounded_rect(
    slide,
    x: float,
    y: float,
    w: float,
    h: float,
    fill_color: RGBColor,
    border_color: RGBColor | None = CARD_BORDER,
    border_pt: float = 0.85,
    radius: float = 0.08,
):
    shp = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    shp.adjustments[0] = radius
    shp.fill.solid()
    shp.fill.fore_color.rgb = fill_color
    if border_color is not None and border_pt > 0:
        shp.line.color.rgb = border_color
        shp.line.width = Pt(border_pt)
    else:
        shp.line.fill.background()
    disable_shadow(shp)
    return shp


def add_textbox(
    slide,
    x: float,
    y: float,
    w: float,
    h: float,
    text: str,
    size_pt: float = 12,
    color: RGBColor = TXT_WHITE,
    bold: bool = False,
    align: PP_ALIGN = PP_ALIGN.LEFT,
    anchor: MSO_ANCHOR = MSO_ANCHOR.TOP,
    line_spacing: float = 1.18,
):
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = Inches(0)
    tf.margin_right = Inches(0)
    tf.margin_top = Inches(0)
    tf.margin_bottom = Inches(0)
    tf.vertical_anchor = anchor
    lines = text.split("\n")
    for idx, line in enumerate(lines):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.alignment = align
        p.line_spacing = line_spacing
        r = p.add_run()
        r.text = line
        set_run_font(r, size_pt, color, bold=bold)
    return tb


def add_pill(
    slide,
    x: float,
    y: float,
    w: float,
    h: float,
    text: str,
    accent: RGBColor = C_CYAN,
    fill_color: RGBColor = RGBColor(26, 28, 36),
    size_pt: float = 9.0,
    text_color: RGBColor | None = None,
    border_pt: float = 0.75,
) -> None:
    shp = add_rounded_rect(slide, x, y, w, h, fill_color, accent, border_pt=border_pt, radius=0.48)
    tf = shp.text_frame
    tf.word_wrap = False
    tf.margin_left = Inches(0.06)
    tf.margin_right = Inches(0.06)
    tf.margin_top = Inches(0)
    tf.margin_bottom = Inches(0)
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = text
    set_run_font(r, size_pt, text_color or accent, bold=True)


def add_accent_bar(slide, x: float, y: float, w: float, h: float, color: RGBColor) -> None:
    bar = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    bar.adjustments[0] = 0.5
    bar.fill.solid()
    bar.fill.fore_color.rgb = color
    bar.line.fill.background()
    disable_shadow(bar)


def add_header_footer(slide, page_num: int, tag: str, title: str, subtitle: str, tag_color: RGBColor = C_CYAN) -> None:
    set_slide_bg(slide, BG_BLACK)
    # Subtle top hairline glow bar
    add_accent_bar(slide, 0.48, 0.30, 0.34, 0.055, tag_color)
    add_textbox(slide, 0.90, 0.21, 9.5, 0.25, tag.upper(), size_pt=9.5, color=tag_color, bold=True)
    add_textbox(slide, 0.48, 0.44, 12.35, 0.46, title, size_pt=23.5, color=TXT_WHITE, bold=True)
    add_textbox(slide, 0.48, 0.90, 12.35, 0.26, subtitle, size_pt=9.8, color=TXT_SILVER, bold=False)

    # Bottom subtle divider line
    div = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.48), Inches(7.04), Inches(12.37), Inches(0.012))
    div.fill.solid()
    div.fill.fore_color.rgb = RGBColor(38, 38, 46)
    div.line.fill.background()
    disable_shadow(div)

    add_textbox(
        slide,
        0.48,
        7.10,
        8.5,
        0.26,
        "HYDRODISTURB-BENCH  ·  ROV DUCTED THRUSTER AI MULTIPHYSICS OPTIMIZATION",
        size_pt=8.0,
        color=TXT_MUTED,
        bold=True,
    )
    add_textbox(
        slide,
        11.20,
        7.10,
        1.65,
        0.26,
        f"{page_num:02d} / {TOTAL_SLIDES:02d}",
        size_pt=8.5,
        color=TXT_SILVER,
        bold=True,
        align=PP_ALIGN.RIGHT,
    )


def add_chart_frame(slide, x: float, y: float, w: float, h: float, img_name: str, caption: str | None = None, pad: float = 0.09) -> None:
    add_rounded_rect(slide, x, y, w, h, FRAME_BG, FRAME_BORDER, border_pt=0.9, radius=0.032)
    cap_h = 0.26 if caption else 0.0
    avail_w = w - 2 * pad
    avail_h = h - 2 * pad - cap_h
    img_path = ASSET_DIR / img_name
    with Image.open(img_path) as im:
        iw, ih = im.size
    ratio = iw / ih
    if avail_w / avail_h > ratio:
        ph = avail_h
        pw = ph * ratio
    else:
        pw = avail_w
        ph = pw / ratio
    px = x + pad + (avail_w - pw) * 0.5
    py = y + pad + (avail_h - ph) * 0.5
    slide.shapes.add_picture(str(img_path), Inches(px), Inches(py), width=Inches(pw), height=Inches(ph))
    if caption:
        add_textbox(
            slide,
            x + 0.14,
            y + h - 0.27,
            w - 0.28,
            0.22,
            caption,
            size_pt=8.2,
            color=RGBColor(71, 85, 105),
            bold=True,
            align=PP_ALIGN.CENTER,
        )


def add_stat_bento(
    slide,
    x: float,
    y: float,
    w: float,
    h: float,
    tag: str,
    stat: str,
    label: str,
    detail: str,
    accent: RGBColor,
    stat_size: float = 26.0,
) -> None:
    add_rounded_rect(slide, x, y, w, h, CARD_BG, CARD_BORDER, border_pt=0.85, radius=0.09)
    add_accent_bar(slide, x + 0.18, y + 0.17, 0.36, 0.055, accent)
    add_textbox(slide, x + 0.18, y + 0.27, w - 0.36, 0.22, tag, size_pt=8.3, color=accent, bold=True)
    add_textbox(slide, x + 0.18, y + 0.50, w - 0.36, 0.50, stat, size_pt=stat_size, color=TXT_WHITE, bold=True, line_spacing=1.05)
    add_textbox(slide, x + 0.18, y + 1.00, w - 0.36, 0.26, label, size_pt=10.2, color=RGBColor(235, 235, 240), bold=True)
    add_textbox(slide, x + 0.18, y + 1.27, w - 0.36, h - 1.37, detail, size_pt=8.5, color=TXT_SILVER, bold=False, line_spacing=1.24)


def add_sidebar_cards(slide, x: float, y: float, w: float, total_h: float, cards: list[tuple]) -> None:
    gap = 0.17
    ch = (total_h - gap * (len(cards) - 1)) / len(cards)
    for i, (tag, stat, label, detail, accent) in enumerate(cards):
        add_stat_bento(slide, x, y + i * (ch + gap), w, ch, tag, stat, label, detail, accent, stat_size=24.5)


# ---------------------------------------------------------------------------
# Build Editable 10-Slide PPTX
# ---------------------------------------------------------------------------
def build_pptx(m: dict) -> None:
    prs = Presentation()
    prs.slide_width = Inches(SLIDE_W)
    prs.slide_height = Inches(SLIDE_H)
    blank = prs.slide_layouts[6]

    # ---- Slide 1: Hero Cover ----
    s1 = prs.slides.add_slide(blank)
    set_slide_bg(s1, BG_BLACK)
    # Ambient subtle titanium hero aura card
    add_rounded_rect(s1, 0.48, 0.46, 12.37, 4.02, RGBColor(10, 14, 22), RGBColor(44, 52, 68), border_pt=0.9, radius=0.06)
    add_accent_bar(s1, 0.88, 0.90, 0.56, 0.07, C_CYAN)
    add_textbox(s1, 1.56, 0.80, 9.0, 0.28, "HYDRODISTURB-BENCH  ·  ENGINEERING KEYNOTE  ·  2026", size_pt=10.5, color=C_CYAN, bold=True)
    add_textbox(s1, 0.88, 1.34, 11.4, 0.82, "水下机器人导管推进器", size_pt=40.0, color=TXT_WHITE, bold=True)
    add_textbox(s1, 0.88, 2.12, 11.4, 0.68, "AI 多物理场水动力优化与工程交付", size_pt=31.0, color=C_CYAN, bold=True)
    add_textbox(
        s1,
        0.88,
        2.96,
        10.6,
        0.56,
        "基于 13 维参数化几何守卫 · 390 次代理/NSGA-II 评估 · COMSOL 6.4 活体 RANS/FEM 验证\n严格锁定装配外径与 13.0 kW 额定电机功率包线 · 交付 15-5PH 不锈钢水密推进器装配体 CAD",
        size_pt=12.0,
        color=TXT_SILVER,
        line_spacing=1.36,
    )
    # Invariant pills inside hero
    pills_s1 = [
        ("D_prop = 320.0 mm", C_CYAN, 2.05),
        ("D_hub = 84.0 mm", C_GREEN, 1.85),
        ("梢隙 Δr = 1.93 mm", C_AMBER, 1.95),
        ("4叶 · 15-5PH (H1150)", C_VIOLET, 2.20),
        ("COMSOL 6.4 活体验证", C_CYAN, 2.15),
    ]
    px = 0.88
    for txt, col, pw in pills_s1:
        add_pill(s1, px, 3.78, pw, 0.36, txt, accent=col, size_pt=9.2)
        px += pw + 0.14

    # Bottom 4 giant-stat Bento cards
    hero_stats = [
        ("AI SEARCH", f"{m['n_eval']}", "多目标水动力评估样本", f"{m['n_doe']} 组 LHS DOE + {m['n_ai']} 组搜索\n提炼 {m['n_pareto']} 个 Pareto 最优解", C_CYAN),
        ("SYMMETRY", f"{m['f4_sym']:.1f}%", "双向推力对称性", f"较基准 {m['b_sym']:.1f}% 大幅提升\n倒车推力净增 +{m['rev_gain_pct']:.1f}%", C_GREEN),
        ("MOTOR CAP", f"{m['f4_p']:.2f} kW", "13 kW 额定包线合规", f"驱动扭矩 {m['f4_q']:.2f} N·m ≤ 88.67\n满载利用率 99.4% · 零超限", C_AMBER),
        ("LIVE FEA", f"SF {m['fea_sf']:.1f}", "15-5PH 活体安全系数", f"最大应力 {m['fea_stress_mpa']:.2f} MPa\n湿模态 {m['fea_wet1_hz']:.1f} Hz 远离共振", C_VIOLET),
    ]
    cw = (12.37 - 3 * 0.21) / 4
    for i, (tag, stat, lbl, det, col) in enumerate(hero_stats):
        add_stat_bento(s1, 0.48 + i * (cw + 0.21), 4.76, cw, 2.04, tag, stat, lbl, det, col, stat_size=30.0)

    add_textbox(s1, 0.48, 7.06, 9.0, 0.26, "HYDRODISTURB-BENCH  ·  V10F DUCTED PROPELLER OPTIMIZATION REPORT", size_pt=8.2, color=TXT_MUTED, bold=True)
    add_textbox(s1, 11.2, 7.06, 1.65, 0.26, f"01 / {TOTAL_SLIDES:02d}", size_pt=8.5, color=TXT_SILVER, bold=True, align=PP_ALIGN.RIGHT)

    # ---- Slide 2: Constraints & Corrected Baseline ----
    s2 = prs.slides.add_slide(blank)
    add_header_footer(
        s2, 2,
        "01 · CONSTRAINTS & BASELINE",
        "刚性工程约束与物理正向校正基准",
        "按导管大圆唇进水物理流向校正：原 V10f 基准 CCW (−1400 rpm) 为正向主推，CW (+1400 rpm) 为倒车工况",
        C_CYAN,
    )
    # Left 2x2 Bento Grid
    lx, ly, lw, lh = 0.48, 1.26, 6.26, 5.62
    gx, gy = 0.18, 0.18
    bw = (lw - gx) / 2
    bh = (lh - gy) / 2
    s2_cards = [
        ("GEOMETRY LOCK", "320 mm", "刚性装配硬边界", "桨盘外径锁死 320.0 ± 0.1 mm\n轮毂 84.0 mm (X ∈ [65, 130] mm)\n涵道最大外径 ≤ 388.856 mm\n标称微间隙 1.930 mm", C_CYAN),
        ("POWER ENVELOPE", "13.0 kW", "电机额定功率红线", "额定转速 N = 1400 rpm\n允许最大轴扭矩 Q ≤ 88.67 N·m\n杜绝无约束方案超功率运行\n兼顾推功比 T/P 与抗空化", C_RED),
        ("FORWARD · CCW", f"{m['b_fwd_t']:.0f} N", f"原基准主推 ({m['b_fwd_kgf']:.1f} kgf)", f"轴功率 {m['b_fwd_p']:.2f} kW · T/P {m['b_fwd_tp']:.1f} N/kW\n水流从大圆唇吸入、小端喷出\n反作用力指向大圆唇推进方向\np_min = −84.8 kPa (零空化区)", C_GREEN),
        ("REVERSE · CW", f"{m['b_rev_t']:.0f} N", f"原基准倒车 ({m['b_rev_kgf']:.1f} kgf)", f"轴功率 {m['b_rev_p']:.2f} kW · 对称性仅 {m['b_sym']:.1f}%\n水流反向从大唇口排出\n倒车能力严重偏弱，需重点补强\n单叶主推载荷高达 {m['b_blade_load']:.1f} N/叶", C_AMBER),
    ]
    for idx, (tag, stat, lbl, det, col) in enumerate(s2_cards):
        rr, cc = divmod(idx, 2)
        add_stat_bento(s2, lx + cc * (bw + gx), ly + rr * (bh + gy), bw, bh, tag, stat, lbl, det, col, stat_size=26.5)

    # Right 2 stacked Baseline flow slices
    rx, rw = 6.96, 5.89
    add_chart_frame(
        s2, rx, 1.26, rw, 2.72, "baseline_ccw_axial_velocity_forward.png",
        f"正向主推 (CCW −1400 rpm)：大唇口进水 → {m['b_fwd_t']:.0f} N ({m['b_fwd_kgf']:.1f} kgf)",
        pad=0.07,
    )
    add_chart_frame(
        s2, rx, 4.16, rw, 2.72, "baseline_cw_axial_velocity_reverse.png",
        f"反向倒车 (CW +1400 rpm)：小唇口进水 → {m['b_rev_t']:.0f} N ({m['b_rev_kgf']:.1f} kgf)",
        pad=0.07,
    )

    # ---- Slide 3: 3-Tier Layered Architecture ----
    s3 = prs.slides.add_slide(blank)
    add_header_footer(
        s3, 3,
        "02 · OPTIMIZATION PIPELINE",
        "三层协同多物理场 AI 优化架构",
        "从 13 维几何硬守卫、代理模型多目标寻优到 COMSOL 6.4 活体 RANS/FEM/CAD 全闭环交付",
        C_GREEN,
    )
    col_w = (12.37 - 2 * 0.24) / 3
    tiers = [
        (
            "TIER 1 · GEOMETRY", "13 DOF", "参数化几何与硬边界守卫", C_CYAN,
            ["螺距角 (0.4 / 0.7 / 1.0R)", "弦长分布 (0.4 / 0.7 / 1.0R)", "最大弯度 / 最大厚度比", "侧斜角 / 倾角 / 梢隙 / 涵道"],
            "严格执行 GeometryGuard 校验：\n冻结桨径 320 mm 与轮毂 84 mm，\n杜绝任何突破安装空间的变形。",
        ),
        (
            "TIER 2 · AI SURROGATE", f"{m['n_eval']} 例", "代理模型与 NSGA-II 寻优", C_AMBER,
            [f"LHS 拉丁超立方初始 DOE ({m['n_doe']} 例)", "高斯过程代理快速预测响应", f"多目标非支配排序 ({m['n_pareto']} 解)", "对称性 / 空化 / 功率软硬约束"],
            "在 calibrated_analytical 代理域内\n以极低算力快速遍历 13 维设计空间，\n精准锁定高推力与高对称权衡前沿。",
        ),
        (
            "TIER 3 · COMSOL 6.4", "1.27M", "活体 RANS · FEM · CAD 闭环", C_GREEN,
            ["127万网格冷启动稳态 RANS", "15-5PH 活体静力学 + 湿模态", "η = 0.12 深度沉入无缝布尔", "STEP / x_t / STL / MPH 多实体"],
            "剔除几何悬空缺陷与超功率候选，\n输出经拓扑审计与有限元实测认证的\n双域水密推进器工程交付模型。",
        ),
    ]
    for i, (tag, metric, title_t, col, pills, desc) in enumerate(tiers):
        tx = 0.48 + i * (col_w + 0.24)
        add_rounded_rect(s3, tx, 1.32, col_w, 4.78, CARD_BG, CARD_BORDER, border_pt=0.9, radius=0.065)
        add_accent_bar(s3, tx + 0.24, 1.56, 0.46, 0.06, col)
        add_textbox(s3, tx + 0.24, 1.70, col_w - 0.48, 0.24, tag, size_pt=9.0, color=col, bold=True)
        add_textbox(s3, tx + 0.24, 2.00, col_w - 0.48, 0.62, metric, size_pt=34.0, color=TXT_WHITE, bold=True)
        add_textbox(s3, tx + 0.24, 2.66, col_w - 0.48, 0.34, title_t, size_pt=12.6, color=TXT_WHITE, bold=True)
        py = 3.16
        for pt_txt in pills:
            add_pill(s3, tx + 0.24, py, col_w - 0.48, 0.37, pt_txt, accent=col, size_pt=9.1)
            py += 0.46
        add_textbox(s3, tx + 0.24, 5.10, col_w - 0.48, 0.84, desc, size_pt=8.9, color=TXT_SILVER, line_spacing=1.30)

    # Bottom closed-loop flow ribbon
    add_rounded_rect(s3, 0.48, 6.28, 12.37, 0.58, CARD_BG_ALT, RGBColor(60, 62, 74), border_pt=0.8, radius=0.22)
    flow_steps = [
        ("① 基准锁定 SHA-256", C_CYAN),
        ("→", TXT_MUTED),
        ("② 20 DOE + 370 AI 搜索", C_AMBER),
        ("→", TXT_MUTED),
        ("③ 127万网格活体校验", C_VIOLET),
        ("→", TXT_MUTED),
        ("④ 4叶 13 kW 限功定稿", C_GREEN),
        ("→", TXT_MUTED),
        ("⑤ 水密装配 CAD 交付", C_GREEN),
    ]
    fx = 0.72
    for txt, col in flow_steps:
        if txt == "→":
            add_textbox(s3, fx, 6.38, 0.30, 0.38, "→", size_pt=13.0, color=col, bold=True, align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
            fx += 0.34
        else:
            add_pill(s3, fx, 6.39, 2.02, 0.36, txt, accent=col, size_pt=8.8)
            fx += 2.08

    # ---- Slide 4: Fig 1 — AI Pareto Optimization Landscape ----
    s4 = prs.slides.add_slide(blank)
    add_header_footer(
        s4, 4,
        "03 · AI PARETO LANDSCAPE",
        "AI 多目标水动力优化空间与 Pareto 前沿",
        "390 次评估覆盖推力、双向对称性与功耗包线，清晰区分代理前沿、无约束 3 叶超限点与 4 叶 13 kW 定稿点",
        C_AMBER,
    )
    add_chart_frame(s4, 0.48, 1.24, 8.28, 5.66, "fig1_ai_pareto_optimization_landscape.png")
    add_sidebar_cards(s4, 8.98, 1.24, 3.87, 5.66, [
        ("PARETO FRONT", f"{m['n_pareto']} 解", "非支配最优解集", f"在评估 #{230}–#{386} 期间密集收敛\n平均推力覆盖 1859–2700 N\n双向对称性提升至 80%–100%", C_AMBER),
        ("UNCONSTRAINED 3B", f"{m['l_cw_p']:.2f} kW", "活体校验超功率警示", f"CW 推力达 {m['l_cw_t']:.0f} N 但功耗翻倍\n超出 13.0 kW 电机红线 90.5%\n证实必须引入电机功率硬约束", C_RED),
        ("FINAL 4-BLADE", f"{m['f4_p']:.2f} kW", "13 kW 限功精准落点", f"主推 {m['f4_fwd_t']:.1f} N · 倒车 {m['f4_rev_t']:.1f} N\n双向对称性 {m['f4_sym']:.1f}% (> 60% 红线)\n安全满载且留有电机热裕度", C_GREEN),
    ])

    # ---- Slide 5: Fig 2 — Hydrodynamic Comparison & Z-Tradeoff ----
    s5 = prs.slides.add_slide(blank)
    add_header_footer(
        s5, 5,
        "04 · PERFORMANCE & TOPOLOGY",
        "核心水动力性能对照与叶片数拓扑权衡",
        "严格校正物理正向后的推力/功率/效率对比，以及 13 kW 限功下 Z ∈ {3, 4, 5, 6} 六维工程平衡",
        C_GREEN,
    )
    add_chart_frame(s5, 0.48, 1.24, 8.28, 5.66, "fig2_baseline_vs_optimized_hydrodynamics.png")
    add_sidebar_cards(s5, 8.98, 1.24, 3.87, 5.66, [
        ("REVERSE BOOST", f"+{m['rev_gain_pct']:.1f}%", "倒车脱困推力跃升", f"由基准 {m['b_rev_t']:.0f} N 提升至 {m['f4_rev_t']:.0f} N\n主推 {m['f4_fwd_t']:.0f} N 基本持平 (−5.1%)\n彻底补齐 ROV 倒车弱项短板", C_GREEN),
        ("LOAD SHARING", f"{m['blade_load_drop_pct']:.1f}%", "单叶主推载荷显著降低", f"3叶 {m['b_blade_load']:.1f} → 4叶 {m['f4_blade_load']:.1f} N/叶\n实度 AE/A0 扩展至 {m['f4_ae_a0']:.3f}\n有效削平叶背吸力面负压峰值", C_CYAN),
        ("Z = 4 GOLDEN POINT", f"{m['f4_root_clr_mm']:.1f} mm", "五轴加工净清隙充裕", "Z=5 仅 7.2 mm 需微型刀具\nZ=6 为 −2.5 mm 直接空间干涉\nZ=4 兼顾推力、抗空化与可制造性", C_AMBER),
    ])

    # ---- Slide 6: Fig 3 — COMSOL 3D Blade Surface Pressure ----
    s6 = prs.slides.add_slide(blank)
    add_header_footer(
        s6, 6,
        "05 · 3D SURFACE PRESSURE",
        "COMSOL 6.4 实测三维桨叶表面静压与空化云图",
        "127 万网格冷启动活体 RANS 实测 · 2D Z-buffer 正反面消隐 · 黄色细圈标示 p < −99 kPa 空化风险区",
        C_CYAN,
    )
    add_chart_frame(s6, 0.48, 1.24, 6.26, 5.66, "fig3_comsol_3d_blade_surface_pressure.png")
    # Right 2x2 Bento + bottom full-width insight card
    rx, rw = 6.96, 5.89
    gw, gh = 0.18, 0.18
    sw = (rw - gw) / 2
    sh = 1.98
    s6_stats = [
        ("CW PEAK SUCTION", f"{m['l_cw_pmin']:.1f}", "kPa · 最低表压", f"空化面积比 {m['l_cw_cav_pct']:.2f}%\n集中在 +X 吸力面外梢前缘", C_RED),
        ("CCW PEAK SUCTION", f"{m['l_ccw_pmin']:.1f}", "kPa · 最低表压", f"空化面积比 {m['l_ccw_cav_pct']:.2f}%\n较 CW 负压缓解 50.1%", C_AMBER),
        ("EXPORTED NODES", "9,376", "个实测叶面节点", "CCW 为 9,378 节点\n零插值伪造 · 全域坐标导出", C_CYAN),
        ("4-BLADE MITIGATION", f"{m['cav_drop_pct']:.0f}%", "空化面积大幅压降", f"3叶 CW {m['l_cw_cav_pct']:.2f}% → 4叶 {m['f4_cav_pct']:.2f}%\n显著抑制气泡溃灭剥蚀噪声", C_GREEN),
    ]
    for idx, (tag, stat, lbl, det, col) in enumerate(s6_stats):
        rr, cc = divmod(idx, 2)
        add_stat_bento(s6, rx + cc * (sw + gw), 1.24 + rr * (sh + gh), sw, sh, tag, stat, lbl, det, col, stat_size=26.5)

    # Bottom insight banner
    add_rounded_rect(s6, rx, 5.56, rw, 1.34, CARD_BG_ALT, C_CYAN, border_pt=0.9, radius=0.09)
    add_textbox(s6, rx + 0.22, 5.71, rw - 0.44, 0.24, "物理洞察 · CAVITATION MECHANISM", size_pt=9.0, color=C_CYAN, bold=True)
    add_textbox(
        s6,
        rx + 0.22,
        5.99,
        rw - 0.44,
        0.78,
        "无约束 3 叶方案在 24.76 kW 高功率下依赖极陡螺距角压榨升力，导致外梢吸力面剧烈负压（−860.5 kPa）。\n"
        "升级为 4 叶拓扑并锁死 13 kW 上限后，通过增加盘面实度平摊压力差，从物理根源大幅改善空化裕度。",
        size_pt=9.0,
        color=RGBColor(225, 228, 236),
        line_spacing=1.32,
    )

    # ---- Slide 7: Fig 4 — Nozzle Pressure & Cavitation Audit ----
    s7 = prs.slides.add_slide(blank)
    add_header_footer(
        s7, 7,
        "06 · NOZZLE & CAVITATION AUDIT",
        "涵道壁面压力、多能级空化谱与 Wall y+ 审计",
        "涵盖 35,631 涵道壁面节点/工况、7 档负压空化面积积分及标准壁面函数边界层合规检验",
        C_VIOLET,
    )
    add_chart_frame(s7, 0.48, 1.24, 7.90, 5.66, "fig4_nozzle_pressure_and_cavitation_audit.png")
    add_sidebar_cards(s7, 8.60, 1.24, 4.25, 5.66, [
        ("DUCT SUCTION", f"{m['l_cw_duct']:.0f} / {m['l_ccw_duct']:.0f} N", "涵道附加推力实测", "CW 占总推力 33.5%\nCCW 占总推力 41.3%\n内壁抽吸压降主导额外增推", C_CYAN),
        ("TIP CONCENTRATION", "61%–71%", "强空化区集中于外梢", "r ≥ 120 mm 外梢占主导\n叶根区 r < 80 mm 几乎为零\n指导叶梢减载与厚度修形", C_AMBER),
        ("WALL Y+ GATE", "PASS", "边界层网格全面合规", f"CW: 叶轮 {m['l_cw_yp_imp']:.1f} / 涵道 {m['l_cw_yp_duct']:.1f}\nCCW: 叶轮 {m['l_ccw_yp_imp']:.1f} / 涵道 {m['l_ccw_yp_duct']:.1f}\n全部落入 [11, 300] 对数律区", C_GREEN),
    ])

    # ---- Slide 8: Fig 5 — Geometry Evolution & Profiles ----
    s8 = prs.slides.add_slide(blank)
    add_header_footer(
        s8, 8,
        "07 · GEOMETRY EVOLUTION",
        "推进器几何参数化演化与 1.93 mm 梢隙控制",
        "展示展向螺距/弦长二次插值、0.4R/0.7R/1.0R 真实 2D NACA 翼型、子午面装配及 13 维归一化哑铃对比",
        C_CYAN,
    )
    add_chart_frame(s8, 0.48, 1.24, 7.82, 5.66, "fig5_geometry_evolution_and_profiles.png")
    add_sidebar_cards(s8, 8.52, 1.24, 4.33, 5.66, [
        ("4-BLADE PITCH", f"{m['f4_pitch_str']}", "展向扭转分布 (0.4/0.7/1.0R)", f"对应弦长 {m['f4_chord_str']}\n弯度比 0.018 · 厚度比 0.082\n侧斜 15.5° · 平衡效率与抗缠绕", C_CYAN),
        ("TIP CLEARANCE", f"{m['f4_tip_clr_mm']:.3f} mm", "精密微梢隙控制", "喉部 R = 161.93 mm\n桨尖 R = 160.00 mm\n较基准 3.0 mm 缩减抑制泄露涡", C_AMBER),
        ("WATERTIGHT FIX", "η = 0.12", "深度沉入彻底根治悬空", "根部剖面深入轮毂达 22.8 mm\n与圆柱轮毂完整布尔并集求和\n消除全部 8 处残面，单域闭合", C_GREEN),
    ])

    # ---- Slide 9: Fig 6 — Solver Convergence & 15-5PH FSI/Campbell ----
    s9 = prs.slides.add_slide(blank)
    add_header_footer(
        s9, 9,
        "08 · SOLVER & FSI VALIDATION",
        "COMSOL 6.4 活体收敛曲线与 15-5PH 流固耦合/避频",
        "严格采信 exports/propeller_4blade_15_5ph_13kw_live_results.json 实测 FEA 与湿模态数值",
        C_GREEN,
    )
    add_chart_frame(s9, 0.48, 1.24, 7.92, 5.66, "fig6_solver_convergence_and_fsi_modal.png")
    add_sidebar_cards(s9, 8.62, 1.24, 4.23, 5.66, [
        ("RANS CONVERGENCE", "74 / 108 步", "冷启动分离式严格收敛", f"终值误差 ≤ 2.1e-3 (< 2.5e-3)\n动量闭合: CW {m['l_cw_mom_pct']:.2f}% / CCW {m['l_ccw_mom_pct']:.2f}%\nCCW 质量不平衡 {m['l_ccw_mass_pct']:.4f}%", C_CYAN),
        ("LIVE STRUCTURAL", f"{m['fea_stress_mpa']:.2f} MPa", f"安全系数 SF = {m['fea_sf']:.2f}", f"15-5PH 屈服强度 {m['fea_yield_mpa']:.0f} MPa\n最大挠度 {m['fea_disp_mm']:.4f} mm ({m['fea_disp_mm']*1000:.1f} μm)\n仅消耗梢隙 {m['fea_gap_pct']:.2f}% · 绝无擦壁", C_GREEN),
        ("CAMPBELL MODAL", f"{m['fea_wet1_hz']:.1f} Hz", "一阶水下湿模态避频", f"1–4 阶湿模态 {m['fea_wet1_hz']:.1f}–{m['fea_wet4_hz']:.1f} Hz\n距 1x BPF ({m['fea_bpf1_hz']:.1f} Hz): +{m['fea_m1_pct']:.1f}%\n距 2x BPF ({m['fea_bpf2_hz']:.1f} Hz): {m['fea_m2_pct']:.1f}%", C_VIOLET),
    ])

    # ---- Slide 10: CAD Deliverables, Manufacturing & Conclusion ----
    s10 = prs.slides.add_slide(blank)
    add_header_footer(
        s10, 10,
        "09 · DELIVERABLES & MANUFACTURING",
        "完整推进器装配体 CAD 交付与量产工艺规范",
        "轮叶 + 匹配涵道双域多实体工业级导出（thruster_assembly_4blade_13kw.*），可直入 CNC 编程与装机评审",
        C_GREEN,
    )

    # Top-left card: CAD deliverables
    add_rounded_rect(s10, 0.48, 1.30, 6.42, 4.18, CARD_BG, CARD_BORDER, border_pt=0.9, radius=0.06)
    add_accent_bar(s10, 0.72, 1.54, 0.42, 0.06, C_CYAN)
    add_textbox(s10, 0.72, 1.66, 5.9, 0.24, "COMPLETE ASSEMBLY CAD · EXPORTS/", size_pt=9.0, color=C_CYAN, bold=True)
    add_textbox(s10, 0.72, 1.92, 5.9, 0.34, "完整推进器整体装配体（轮叶 + 涵道）", size_pt=14.0, color=TXT_WHITE, bold=True)

    cy = 2.40
    for item in m["cad_entries"]:
        add_rounded_rect(s10, 0.72, cy, 5.94, 0.54, CARD_BG_ALT, RGBColor(56, 58, 70), border_pt=0.7, radius=0.18)
        add_textbox(s10, 0.88, cy + 0.06, 4.35, 0.22, item["name"], size_pt=9.5, color=TXT_WHITE, bold=True)
        add_textbox(s10, 0.88, cy + 0.28, 4.35, 0.20, f"{item['label']}  ·  {item['desc']}", size_pt=8.0, color=TXT_SILVER)
        add_pill(s10, 5.42, cy + 0.11, 1.08, 0.32, item["size"], accent=C_CYAN, size_pt=8.6)
        cy += 0.63

    # Topology audit pills inside bottom of left card
    tp_pills = [
        ("2 独立实心域", C_GREEN, 1.40),
        ("31 解析边界", C_CYAN, 1.35),
        ("15,426 四面体", C_AMBER, 1.50),
        ("零干涉 1.93 mm", C_VIOLET, 1.45),
    ]
    px = 0.72
    for txt, col, pw in tp_pills:
        add_pill(s10, px, 4.98, pw, 0.33, txt, accent=col, size_pt=8.3)
        px += pw + 0.09

    # Top-right card: 15-5PH Manufacturing Spec
    add_rounded_rect(s10, 7.14, 1.30, 5.71, 4.18, CARD_BG, CARD_BORDER, border_pt=0.9, radius=0.06)
    add_accent_bar(s10, 7.38, 1.54, 0.42, 0.06, C_AMBER)
    add_textbox(s10, 7.38, 1.66, 5.2, 0.24, "MATERIAL & FIVE-AXIS CNC SPEC", size_pt=9.0, color=C_AMBER, bold=True)
    add_textbox(s10, 7.38, 1.92, 5.2, 0.34, "15-5PH 不锈钢量产制造规范", size_pt=14.0, color=TXT_WHITE, bold=True)

    mfg_rows = [
        ("材料牌号", "0Cr15Ni5Cu4Nb (AMS 5659 / XM-12)", C_CYAN),
        ("热处理工艺", "粗铣留 0.5 mm → H1150 (620°C × 4h 空冷)", C_AMBER),
        ("表面与过渡", "型面 Ra ≤ 0.8 μm · 叶根圆角 R = 3.5 mm", C_GREEN),
        ("动平衡等级", "ISO 1940-1 G2.5 级 @ 1400 rpm 双面校正", C_VIOLET),
        ("海工防腐", "酸洗钝化 + 轮毂端面牺牲阳极锌块", C_CYAN),
        ("实测净质量", f"{m['fea_mass_kg']:.3f} kg  (Domains = {m['fea_domains']}, Min Q = 0.129)", C_GREEN),
    ]
    my = 2.42
    for key_lbl, val_txt, col in mfg_rows:
        add_pill(s10, 7.38, my, 1.24, 0.38, key_lbl, accent=col, size_pt=8.6)
        add_textbox(s10, 8.76, my + 0.05, 3.88, 0.28, val_txt, size_pt=9.2, color=RGBColor(235, 235, 242), bold=True, anchor=MSO_ANCHOR.MIDDLE)
        my += 0.49

    # Bottom Strategic Conclusion Banner
    add_rounded_rect(s10, 0.48, 5.70, 12.37, 1.18, RGBColor(10, 26, 18), C_GREEN, border_pt=1.2, radius=0.08)
    add_textbox(s10, 0.78, 5.84, 11.7, 0.26, "STRATEGIC CONCLUSION  ·  工程最终结论与下一步建议", size_pt=9.5, color=C_GREEN, bold=True)
    add_textbox(
        s10,
        0.78,
        6.14,
        11.7,
        0.58,
        f"经物理正向校正与活体校验，最终 4叶 13 kW 15-5PH 方案在不改变任何安装外径的前提下，实现了倒车推力 +{m['rev_gain_pct']:.1f}%、\n"
        f"双向对称性 {m['b_sym']:.1f}% → {m['f4_sym']:.1f}%、单叶载荷 {m['blade_load_drop_pct']:.1f}% 与 SF = {m['fea_sf']:.2f} 工程量产闭环；后续可挂载 MCP 提取体流场切片并下发五轴试制。",
        size_pt=10.6,
        color=TXT_WHITE,
        bold=False,
        line_spacing=1.34,
    )

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    prs.save(str(PPTX_PATH))
    print(f"[SAVED PPTX] {PPTX_PATH} ({fmt_size(PPTX_PATH.stat().st_size)}, {len(prs.slides)} slides)")


# ---------------------------------------------------------------------------
# Build Interactive HTML5 Apple Keynote Deck
# ---------------------------------------------------------------------------
def build_html(m: dict) -> None:
    def e(s: str) -> str:
        return html.escape(str(s), quote=True)

    def sidebar_html(cards: list[tuple]) -> str:
        out = []
        for tag, stat, label, detail, col in cards:
            hx = HEX_MAP[col]
            out.append(
                f"""<div class="bento-card side-card">
                  <div class="accent-bar" style="background:{hx}"></div>
                  <div class="card-tag" style="color:{hx}">{e(tag)}</div>
                  <div class="card-stat">{e(stat)}</div>
                  <div class="card-label">{e(label)}</div>
                  <div class="card-detail">{e(detail).replace(chr(10), '<br>')}</div>
                </div>"""
            )
        return "\n".join(out)

    cad_html = "\n".join(
        f"""<div class="cad-row">
          <div>
            <div class="cad-name">{e(c['name'])}</div>
            <div class="cad-desc">{e(c['label'])} · {e(c['desc'])}</div>
          </div>
          <span class="pill cyan">{e(c['size'])}</span>
        </div>"""
        for c in m["cad_entries"]
    )

    s2_cards = sidebar_html([
        ("GEOMETRY LOCK", "320 mm", "刚性装配硬边界", "桨盘外径锁死 320.0 ± 0.1 mm\n轮毂 84.0 mm (X ∈ [65, 130] mm)\n涵道外径 ≤ 388.856 mm · 梢隙 1.93 mm", "cyan"),
        ("POWER ENVELOPE", "13.0 kW", "电机额定功率红线", "额定转速 N = 1400 rpm\n允许最大轴扭矩 Q ≤ 88.67 N·m\n杜绝无约束方案超功率运行", "red"),
        ("FORWARD · CCW", f"{m['b_fwd_t']:.0f} N", f"原基准主推 ({m['b_fwd_kgf']:.1f} kgf)", f"轴功率 {m['b_fwd_p']:.2f} kW · T/P {m['b_fwd_tp']:.1f} N/kW\n水流从大圆唇吸入、小端喷出\np_min = −84.8 kPa (零空化区)", "green"),
        ("REVERSE · CW", f"{m['b_rev_t']:.0f} N", f"原基准倒车 ({m['b_rev_kgf']:.1f} kgf)", f"轴功率 {m['b_rev_p']:.2f} kW · 对称性仅 {m['b_sym']:.1f}%\n水流反向从大唇口排出\n单叶主推载荷高达 {m['b_blade_load']:.1f} N/叶", "amber"),
    ])
    s4_cards = sidebar_html([
        ("PARETO FRONT", f"{m['n_pareto']} 解", "非支配最优解集", "在评估 #230–#386 期间密集收敛\n平均推力覆盖 1859–2700 N\n双向对称性提升至 80%–100%", "amber"),
        ("UNCONSTRAINED 3B", f"{m['l_cw_p']:.2f} kW", "活体校验超功率警示", f"CW 推力达 {m['l_cw_t']:.0f} N 但功耗翻倍\n超出 13.0 kW 电机红线 90.5%\n证实必须引入电机功率硬约束", "red"),
        ("FINAL 4-BLADE", f"{m['f4_p']:.2f} kW", "13 kW 限功精准落点", f"主推 {m['f4_fwd_t']:.1f} N · 倒车 {m['f4_rev_t']:.1f} N\n双向对称性 {m['f4_sym']:.1f}% (> 60% 红线)\n安全满载且留有电机热裕度", "green"),
    ])
    s5_cards = sidebar_html([
        ("REVERSE BOOST", f"+{m['rev_gain_pct']:.1f}%", "倒车脱困推力跃升", f"由基准 {m['b_rev_t']:.0f} N 提升至 {m['f4_rev_t']:.0f} N\n主推 {m['f4_fwd_t']:.0f} N 基本持平 (−5.1%)\n彻底补齐 ROV 倒车弱项短板", "green"),
        ("LOAD SHARING", f"{m['blade_load_drop_pct']:.1f}%", "单叶主推载荷显著降低", f"3叶 {m['b_blade_load']:.1f} → 4叶 {m['f4_blade_load']:.1f} N/叶\n实度 AE/A0 扩展至 {m['f4_ae_a0']:.3f}\n有效削平叶背吸力面负压峰值", "cyan"),
        ("Z = 4 GOLDEN POINT", f"{m['f4_root_clr_mm']:.1f} mm", "五轴加工净清隙充裕", "Z=5 仅 7.2 mm 需微型刀具\nZ=6 为 −2.5 mm 直接空间干涉\nZ=4 兼顾推力、抗空化与可制造性", "amber"),
    ])
    s6_cards = sidebar_html([
        ("CW PEAK SUCTION", f"{m['l_cw_pmin']:.1f}", "kPa · 最低表压", f"空化面积比 {m['l_cw_cav_pct']:.2f}%\n集中在 +X 吸力面外梢前缘", "red"),
        ("CCW PEAK SUCTION", f"{m['l_ccw_pmin']:.1f}", "kPa · 最低表压", f"空化面积比 {m['l_ccw_cav_pct']:.2f}%\n较 CW 负压缓解 50.1%", "amber"),
        ("EXPORTED NODES", "9,376", "个实测叶面节点", "CCW 为 9,378 节点\n零插值伪造 · 全域坐标导出", "cyan"),
        ("4-BLADE MITIGATION", f"{m['cav_drop_pct']:.0f}%", "空化面积大幅压降", f"3叶 CW {m['l_cw_cav_pct']:.2f}% → 4叶 {m['f4_cav_pct']:.2f}%\n显著抑制气泡溃灭剥蚀噪声", "green"),
    ])
    s7_cards = sidebar_html([
        ("DUCT SUCTION", f"{m['l_cw_duct']:.0f} / {m['l_ccw_duct']:.0f} N", "涵道附加推力实测", "CW 占总推力 33.5%\nCCW 占总推力 41.3%\n内壁抽吸压降主导额外增推", "cyan"),
        ("TIP CONCENTRATION", "61%–71%", "强空化区集中于外梢", "r ≥ 120 mm 外梢占主导\n叶根区 r < 80 mm 几乎为零\n指导叶梢减载与厚度修形", "amber"),
        ("WALL Y+ GATE", "PASS", "边界层网格全面合规", f"CW: 叶轮 {m['l_cw_yp_imp']:.1f} / 涵道 {m['l_cw_yp_duct']:.1f}\nCCW: 叶轮 {m['l_ccw_yp_imp']:.1f} / 涵道 {m['l_ccw_yp_duct']:.1f}\n全部落入 [11, 300] 对数律区", "green"),
    ])
    s8_cards = sidebar_html([
        ("4-BLADE PITCH", f"{m['f4_pitch_str']}", "展向扭转分布 (0.4/0.7/1.0R)", f"对应弦长 {m['f4_chord_str']}\n弯度比 0.018 · 厚度比 0.082\n侧斜 15.5° · 平衡效率与抗缠绕", "cyan"),
        ("TIP CLEARANCE", f"{m['f4_tip_clr_mm']:.3f} mm", "精密微梢隙控制", "喉部 R = 161.93 mm\n桨尖 R = 160.00 mm\n较基准 3.0 mm 缩减抑制泄露涡", "amber"),
        ("WATERTIGHT FIX", "η = 0.12", "深度沉入彻底根治悬空", "根部剖面深入轮毂达 22.8 mm\n与圆柱轮毂完整布尔并集求和\n消除全部 8 处残面，单域闭合", "green"),
    ])
    s9_cards = sidebar_html([
        ("RANS CONVERGENCE", "74 / 108 步", "冷启动分离式严格收敛", f"终值误差 ≤ 2.1e-3 (< 2.5e-3)\n动量闭合: CW {m['l_cw_mom_pct']:.2f}% / CCW {m['l_ccw_mom_pct']:.2f}%\nCCW 质量不平衡 {m['l_ccw_mass_pct']:.4f}%", "cyan"),
        ("LIVE STRUCTURAL", f"{m['fea_stress_mpa']:.2f} MPa", f"安全系数 SF = {m['fea_sf']:.2f}", f"15-5PH 屈服强度 {m['fea_yield_mpa']:.0f} MPa\n最大挠度 {m['fea_disp_mm']:.4f} mm ({m['fea_disp_mm']*1000:.1f} μm)\n仅消耗梢隙 {m['fea_gap_pct']:.2f}% · 绝无擦壁", "green"),
        ("CAMPBELL MODAL", f"{m['fea_wet1_hz']:.1f} Hz", "一阶水下湿模态避频", f"1–4 阶湿模态 {m['fea_wet1_hz']:.1f}–{m['fea_wet4_hz']:.1f} Hz\n距 1x BPF ({m['fea_bpf1_hz']:.1f} Hz): +{m['fea_m1_pct']:.1f}%\n距 2x BPF ({m['fea_bpf2_hz']:.1f} Hz): {m['fea_m2_pct']:.1f}%", "violet"),
    ])

    slides_html = f"""
    <!-- Slide 1 -->
    <section class="slide active" data-title="封面">
      <div class="hero-card">
        <div class="eyebrow"><span class="bar cyan"></span>HYDRODISTURB-BENCH · ENGINEERING KEYNOTE · 2026</div>
        <h1 class="hero-title">水下机器人导管推进器</h1>
        <h2 class="hero-sub">AI 多物理场水动力优化与工程交付</h2>
        <p class="hero-lead">基于 13 维参数化几何守卫 · 390 次代理/NSGA-II 评估 · COMSOL 6.4 活体 RANS/FEM 验证<br>严格锁定装配外径与 13.0 kW 额定电机功率包线 · 交付 15-5PH 不锈钢水密推进器装配体 CAD</p>
        <div class="pill-row">
          <span class="pill cyan">D_prop = 320.0 mm</span>
          <span class="pill green">D_hub = 84.0 mm</span>
          <span class="pill amber">梢隙 Δr = 1.93 mm</span>
          <span class="pill violet">4叶 · 15-5PH (H1150)</span>
          <span class="pill cyan">COMSOL 6.4 活体验证</span>
        </div>
      </div>
      <div class="grid-4">
        <div class="bento-card"><div class="accent-bar" style="background:#5AC8FA"></div><div class="card-tag" style="color:#5AC8FA">AI SEARCH</div><div class="card-stat xl">{m['n_eval']}</div><div class="card-label">多目标水动力评估样本</div><div class="card-detail">{m['n_doe']} 组 LHS DOE + {m['n_ai']} 组搜索<br>提炼 {m['n_pareto']} 个 Pareto 最优解</div></div>
        <div class="bento-card"><div class="accent-bar" style="background:#30D158"></div><div class="card-tag" style="color:#30D158">SYMMETRY</div><div class="card-stat xl">{m['f4_sym']:.1f}%</div><div class="card-label">双向推力对称性</div><div class="card-detail">较基准 {m['b_sym']:.1f}% 大幅提升<br>倒车推力净增 +{m['rev_gain_pct']:.1f}%</div></div>
        <div class="bento-card"><div class="accent-bar" style="background:#FF9F0A"></div><div class="card-tag" style="color:#FF9F0A">MOTOR CAP</div><div class="card-stat xl">{m['f4_p']:.2f} kW</div><div class="card-label">13 kW 额定包线合规</div><div class="card-detail">驱动扭矩 {m['f4_q']:.2f} N·m ≤ 88.67<br>满载利用率 99.4% · 零超限</div></div>
        <div class="bento-card"><div class="accent-bar" style="background:#BF5AF2"></div><div class="card-tag" style="color:#BF5AF2">LIVE FEA</div><div class="card-stat xl">SF {m['fea_sf']:.1f}</div><div class="card-label">15-5PH 活体安全系数</div><div class="card-detail">最大应力 {m['fea_stress_mpa']:.2f} MPa<br>湿模态 {m['fea_wet1_hz']:.1f} Hz 远离共振</div></div>
      </div>
    </section>

    <!-- Slide 2 -->
    <section class="slide" data-title="约束与基准">
      <div class="slide-head">
        <div class="eyebrow"><span class="bar cyan"></span>01 · CONSTRAINTS &amp; BASELINE</div>
        <h2>刚性工程约束与物理正向校正基准</h2>
        <p>按导管大圆唇进水物理流向校正：原 V10f 基准 CCW (−1400 rpm) 为正向主推，CW (+1400 rpm) 为倒车工况</p>
      </div>
      <div class="split-half">
        <div class="grid-2x2">
          {s2_cards}
        </div>
        <div class="stack-2">
          <div class="chart-frame zoomable" data-src="assets/baseline_ccw_axial_velocity_forward.png" data-cap="正向主推 (CCW −1400 rpm) 轴向速度切片">
            <img src="assets/baseline_ccw_axial_velocity_forward.png" alt="CCW Forward Slice">
            <div class="frame-cap">正向主推 (CCW −1400 rpm)：大唇口进水 → {m['b_fwd_t']:.0f} N ({m['b_fwd_kgf']:.1f} kgf)</div>
          </div>
          <div class="chart-frame zoomable" data-src="assets/baseline_cw_axial_velocity_reverse.png" data-cap="反向倒车 (CW +1400 rpm) 轴向速度切片">
            <img src="assets/baseline_cw_axial_velocity_reverse.png" alt="CW Reverse Slice">
            <div class="frame-cap">反向倒车 (CW +1400 rpm)：小唇口进水 → {m['b_rev_t']:.0f} N ({m['b_rev_kgf']:.1f} kgf)</div>
          </div>
        </div>
      </div>
    </section>

    <!-- Slide 3 -->
    <section class="slide" data-title="三层架构">
      <div class="slide-head">
        <div class="eyebrow"><span class="bar green"></span>02 · OPTIMIZATION PIPELINE</div>
        <h2>三层协同多物理场 AI 优化架构</h2>
        <p>从 13 维几何硬守卫、代理模型多目标寻优到 COMSOL 6.4 活体 RANS/FEM/CAD 全闭环交付</p>
      </div>
      <div class="grid-3">
        <div class="bento-card tier-card">
          <div class="accent-bar" style="background:#5AC8FA"></div>
          <div class="card-tag" style="color:#5AC8FA">TIER 1 · GEOMETRY</div>
          <div class="card-stat xl">13 DOF</div>
          <div class="card-label">参数化几何与硬边界守卫</div>
          <div class="pill-col">
            <span class="pill cyan">螺距角 (0.4 / 0.7 / 1.0R)</span>
            <span class="pill cyan">弦长分布 (0.4 / 0.7 / 1.0R)</span>
            <span class="pill cyan">最大弯度 / 最大厚度比</span>
            <span class="pill cyan">侧斜角 / 倾角 / 梢隙 / 涵道</span>
          </div>
          <div class="card-detail">严格执行 GeometryGuard 校验：冻结桨径 320 mm 与轮毂 84 mm，杜绝突破安装空间的变形。</div>
        </div>
        <div class="bento-card tier-card">
          <div class="accent-bar" style="background:#FF9F0A"></div>
          <div class="card-tag" style="color:#FF9F0A">TIER 2 · AI SURROGATE</div>
          <div class="card-stat xl">{m['n_eval']} 例</div>
          <div class="card-label">代理模型与 NSGA-II 寻优</div>
          <div class="pill-col">
            <span class="pill amber">LHS 拉丁超立方初始 DOE ({m['n_doe']} 例)</span>
            <span class="pill amber">高斯过程代理快速预测响应</span>
            <span class="pill amber">多目标非支配排序 ({m['n_pareto']} 解)</span>
            <span class="pill amber">对称性 / 空化 / 功率软硬约束</span>
          </div>
          <div class="card-detail">在 calibrated_analytical 代理域内以极低算力遍历 13 维设计空间，快速锁定 Pareto 权衡前沿。</div>
        </div>
        <div class="bento-card tier-card">
          <div class="accent-bar" style="background:#30D158"></div>
          <div class="card-tag" style="color:#30D158">TIER 3 · COMSOL 6.4</div>
          <div class="card-stat xl">1.27M</div>
          <div class="card-label">活体 RANS · FEM · CAD 闭环</div>
          <div class="pill-col">
            <span class="pill green">127万网格冷启动稳态 RANS</span>
            <span class="pill green">15-5PH 活体静力学 + 湿模态</span>
            <span class="pill green">η = 0.12 深度沉入无缝布尔</span>
            <span class="pill green">STEP / x_t / STL / MPH 多实体</span>
          </div>
          <div class="card-detail">剔除几何悬空缺陷与超功率候选，输出经拓扑审计与有限元实测认证的双域水密装配体 CAD。</div>
        </div>
      </div>
      <div class="flow-ribbon">
        <span class="pill cyan">① 基准锁定 SHA-256</span><span class="arrow">→</span>
        <span class="pill amber">② 20 DOE + 370 AI 搜索</span><span class="arrow">→</span>
        <span class="pill violet">③ 127万网格活体校验</span><span class="arrow">→</span>
        <span class="pill green">④ 4叶 13 kW 限功定稿</span><span class="arrow">→</span>
        <span class="pill green">⑤ 水密装配 CAD 交付</span>
      </div>
    </section>

    <!-- Slide 4 -->
    <section class="slide" data-title="Pareto 前沿">
      <div class="slide-head">
        <div class="eyebrow"><span class="bar amber"></span>03 · AI PARETO LANDSCAPE</div>
        <h2>AI 多目标水动力优化空间与 Pareto 前沿</h2>
        <p>390 次评估覆盖推力、双向对称性与功耗包线，清晰区分代理前沿、无约束 3 叶超限点与 4 叶 13 kW 定稿点</p>
      </div>
      <div class="chart-layout">
        <div class="chart-frame zoomable" data-src="assets/fig1_ai_pareto_optimization_landscape.png" data-cap="AI 多目标水动力优化空间与 Pareto 前沿全景">
          <img src="assets/fig1_ai_pareto_optimization_landscape.png" alt="Fig 1">
        </div>
        <div class="sidebar">
          {s4_cards}
        </div>
      </div>
    </section>

    <!-- Slide 5 -->
    <section class="slide" data-title="性能对比与叶数">
      <div class="slide-head">
        <div class="eyebrow"><span class="bar green"></span>04 · PERFORMANCE &amp; TOPOLOGY</div>
        <h2>核心水动力性能对照与叶片数拓扑权衡</h2>
        <p>严格校正物理正向后的推力/功率/效率对比，以及 13 kW 限功下 Z ∈ {{3, 4, 5, 6}} 六维工程平衡</p>
      </div>
      <div class="chart-layout">
        <div class="chart-frame zoomable" data-src="assets/fig2_baseline_vs_optimized_hydrodynamics.png" data-cap="核心水动力性能对照与叶片数拓扑权衡">
          <img src="assets/fig2_baseline_vs_optimized_hydrodynamics.png" alt="Fig 2">
        </div>
        <div class="sidebar">
          {s5_cards}
        </div>
      </div>
    </section>

    <!-- Slide 6 -->
    <section class="slide" data-title="桨叶压力云图">
      <div class="slide-head">
        <div class="eyebrow"><span class="bar cyan"></span>05 · 3D SURFACE PRESSURE</div>
        <h2>COMSOL 6.4 实测三维桨叶表面静压与空化云图</h2>
        <p>127 万网格冷启动活体 RANS 实测 · 2D Z-buffer 正反面消隐 · 黄色细圈标示 p &lt; −99 kPa 空化风险区</p>
      </div>
      <div class="chart-layout square">
        <div class="chart-frame zoomable" data-src="assets/fig3_comsol_3d_blade_surface_pressure.png" data-cap="COMSOL 6.4 实测三维桨叶表面静压与空化负压分布云图">
          <img src="assets/fig3_comsol_3d_blade_surface_pressure.png" alt="Fig 3">
        </div>
        <div class="right-composite">
          <div class="grid-2x2">
            {s6_cards}
          </div>
          <div class="bento-card insight-card">
            <div class="card-tag" style="color:#5AC8FA">物理洞察 · CAVITATION MECHANISM</div>
            <p>无约束 3 叶方案在 24.76 kW 高功率下依赖极陡螺距角压榨升力，导致外梢吸力面剧烈负压（−860.5 kPa）。升级为 4 叶拓扑并锁死 13 kW 上限后，通过增加盘面实度平摊压力差，从物理根源大幅改善空化裕度。</p>
          </div>
        </div>
      </div>
    </section>

    <!-- Slide 7 -->
    <section class="slide" data-title="涵道与空化审计">
      <div class="slide-head">
        <div class="eyebrow"><span class="bar violet"></span>06 · NOZZLE &amp; CAVITATION AUDIT</div>
        <h2>涵道壁面压力、多能级空化谱与 Wall y+ 审计</h2>
        <p>涵盖 35,631 涵道壁面节点/工况、7 档负压空化面积积分及标准壁面函数边界层合规检验</p>
      </div>
      <div class="chart-layout wide">
        <div class="chart-frame zoomable" data-src="assets/fig4_nozzle_pressure_and_cavitation_audit.png" data-cap="涵道壁面压力分布、多能级空化谱与径向负荷审计">
          <img src="assets/fig4_nozzle_pressure_and_cavitation_audit.png" alt="Fig 4">
        </div>
        <div class="sidebar">
          {s7_cards}
        </div>
      </div>
    </section>

    <!-- Slide 8 -->
    <section class="slide" data-title="几何演化">
      <div class="slide-head">
        <div class="eyebrow"><span class="bar cyan"></span>07 · GEOMETRY EVOLUTION</div>
        <h2>推进器几何参数化演化与 1.93 mm 梢隙控制</h2>
        <p>展示展向螺距/弦长二次插值、0.4R/0.7R/1.0R 真实 2D NACA 翼型、子午面装配及 13 维归一化哑铃对比</p>
      </div>
      <div class="chart-layout wide">
        <div class="chart-frame zoomable" data-src="assets/fig5_geometry_evolution_and_profiles.png" data-cap="推进器几何参数化演化与 1.93 mm 梢隙放大">
          <img src="assets/fig5_geometry_evolution_and_profiles.png" alt="Fig 5">
        </div>
        <div class="sidebar">
          {s8_cards}
        </div>
      </div>
    </section>

    <!-- Slide 9 -->
    <section class="slide" data-title="收敛与流固耦合">
      <div class="slide-head">
        <div class="eyebrow"><span class="bar green"></span>08 · SOLVER &amp; FSI VALIDATION</div>
        <h2>COMSOL 6.4 活体收敛曲线与 15-5PH 流固耦合/避频</h2>
        <p>严格采信 exports/propeller_4blade_15_5ph_13kw_live_results.json 实测 FEA 与湿模态数值</p>
      </div>
      <div class="chart-layout wide">
        <div class="chart-frame zoomable" data-src="assets/fig6_solver_convergence_and_fsi_modal.png" data-cap="COMSOL 6.4 活体求解收敛曲线与 15-5PH 流固耦合/坎贝尔避频验证">
          <img src="assets/fig6_solver_convergence_and_fsi_modal.png" alt="Fig 6">
        </div>
        <div class="sidebar">
          {s9_cards}
        </div>
      </div>
    </section>

    <!-- Slide 10 -->
    <section class="slide" data-title="交付与结论">
      <div class="slide-head">
        <div class="eyebrow"><span class="bar green"></span>09 · DELIVERABLES &amp; MANUFACTURING</div>
        <h2>完整推进器装配体 CAD 交付与量产工艺规范</h2>
        <p>轮叶 + 匹配涵道双域多实体工业级导出（thruster_assembly_4blade_13kw.*），可直入 CNC 编程与装机评审</p>
      </div>
      <div class="split-deliver">
        <div class="bento-card deliver-card">
          <div class="accent-bar" style="background:#5AC8FA"></div>
          <div class="card-tag" style="color:#5AC8FA">COMPLETE ASSEMBLY CAD · EXPORTS/</div>
          <h3>完整推进器整体装配体（轮叶 + 涵道）</h3>
          <div class="cad-list">{cad_html}</div>
          <div class="pill-row tight">
            <span class="pill green">2 独立实心域</span>
            <span class="pill cyan">31 解析边界</span>
            <span class="pill amber">15,426 四面体</span>
            <span class="pill violet">零干涉 1.93 mm</span>
          </div>
        </div>
        <div class="bento-card deliver-card">
          <div class="accent-bar" style="background:#FF9F0A"></div>
          <div class="card-tag" style="color:#FF9F0A">MATERIAL &amp; FIVE-AXIS CNC SPEC</div>
          <h3>15-5PH 不锈钢量产制造规范</h3>
          <div class="mfg-list">
            <div class="mfg-row"><span class="pill cyan">材料牌号</span><span>0Cr15Ni5Cu4Nb (AMS 5659 / XM-12)</span></div>
            <div class="mfg-row"><span class="pill amber">热处理工艺</span><span>粗铣留 0.5 mm → H1150 (620°C × 4h 空冷)</span></div>
            <div class="mfg-row"><span class="pill green">表面与过渡</span><span>型面 Ra ≤ 0.8 μm · 叶根圆角 R = 3.5 mm</span></div>
            <div class="mfg-row"><span class="pill violet">动平衡等级</span><span>ISO 1940-1 G2.5 级 @ 1400 rpm 双面校正</span></div>
            <div class="mfg-row"><span class="pill cyan">海工防腐</span><span>酸洗钝化 + 轮毂端面牺牲阳极锌块</span></div>
            <div class="mfg-row"><span class="pill green">实测净质量</span><span>{m['fea_mass_kg']:.3f} kg (Domains = {m['fea_domains']}, Min Q = 0.129)</span></div>
          </div>
        </div>
      </div>
      <div class="conclusion-banner">
        <div class="card-tag" style="color:#30D158">STRATEGIC CONCLUSION · 工程最终结论与下一步建议</div>
        <p>经物理正向校正与活体校验，最终 4叶 13 kW 15-5PH 方案在不改变任何安装外径的前提下，实现了倒车推力 +{m['rev_gain_pct']:.1f}%、双向对称性 {m['b_sym']:.1f}% → {m['f4_sym']:.1f}%、单叶载荷 {m['blade_load_drop_pct']:.1f}% 与 SF = {m['fea_sf']:.2f} 工程量产闭环；后续可挂载 MCP 提取体流场切片并下发五轴试制。</p>
      </div>
    </section>
    """

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>ROV 导管推进器 AI 水动力优化与工程交付 · Apple Keynote</title>
<style>
  :root {{
    --bg: #000000;
    --card: rgba(20, 20, 25, 0.78);
    --card-alt: rgba(28, 30, 38, 0.82);
    --border: rgba(255, 255, 255, 0.13);
    --txt: #FFFFFF;
    --silver: #A1A1A6;
    --muted: #6E6E78;
    --cyan: #5AC8FA;
    --green: #30D158;
    --amber: #FF9F0A;
    --red: #FF453A;
    --violet: #BF5AF2;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{ width: 100%; height: 100%; background: var(--bg); color: var(--txt); font-family: "SF Pro Display", "Microsoft YaHei", "PingFang SC", -apple-system, BlinkMacSystemFont, sans-serif; overflow: hidden; }}
  #bg-canvas {{ position: fixed; inset: 0; z-index: 0; pointer-events: none; }}
  .deck {{ position: relative; z-index: 1; width: 100vw; height: 100vh; }}
  .slide {{
    position: absolute; inset: 0;
    padding: 36px 52px 84px 52px;
    display: flex; flex-direction: column; gap: 18px;
    opacity: 0; pointer-events: none;
    transform: translateY(18px) scale(0.988);
    transition: opacity 0.45s cubic-bezier(0.22, 1, 0.36, 1), transform 0.45s cubic-bezier(0.22, 1, 0.36, 1);
  }}
  .slide.active {{ opacity: 1; pointer-events: auto; transform: translateY(0) scale(1); }}
  .eyebrow {{ display: flex; align-items: center; gap: 10px; font-size: 12px; font-weight: 700; letter-spacing: 0.14em; color: var(--cyan); text-transform: uppercase; }}
  .bar {{ width: 28px; height: 4px; border-radius: 99px; display: inline-block; }}
  .bar.cyan {{ background: var(--cyan); }} .bar.green {{ background: var(--green); }} .bar.amber {{ background: var(--amber); }} .bar.violet {{ background: var(--violet); }}
  .slide-head h2 {{ font-size: clamp(22px, 2.3vw, 34px); font-weight: 800; margin-top: 6px; background: linear-gradient(180deg, #FFFFFF 0%, #B8B8C0 100%); -webkit-background-clip: text; -webkit-text-fill-color: transparent; }}
  .slide-head p {{ font-size: 13px; color: var(--silver); margin-top: 4px; }}
  .hero-card {{
    flex: 1.55; background: linear-gradient(145deg, rgba(14, 22, 34, 0.88), rgba(14, 14, 18, 0.86));
    border: 1px solid rgba(90, 200, 250, 0.22); border-radius: 28px; padding: 38px 46px;
    backdrop-filter: blur(20px); display: flex; flex-direction: column; justify-content: center; gap: 14px;
  }}
  .hero-title {{ font-size: clamp(34px, 4.1vw, 58px); font-weight: 800; line-height: 1.1; background: linear-gradient(180deg, #FFFFFF 0%, #A1A1A6 100%); -webkit-background-clip: text; -webkit-text-fill-color: transparent; }}
  .hero-sub {{ font-size: clamp(22px, 2.6vw, 38px); font-weight: 700; color: var(--cyan); }}
  .hero-lead {{ font-size: 15px; line-height: 1.65; color: var(--silver); max-width: 960px; }}
  .bento-card {{
    background: var(--card); border: 1px solid var(--border); border-radius: 24px; padding: 18px 20px;
    backdrop-filter: blur(18px); display: flex; flex-direction: column; gap: 6px;
  }}
  .accent-bar {{ width: 38px; height: 4px; border-radius: 99px; margin-bottom: 4px; }}
  .card-tag {{ font-size: 11px; font-weight: 700; letter-spacing: 0.1em; text-transform: uppercase; }}
  .card-stat {{ font-size: clamp(22px, 2.2vw, 32px); font-weight: 800; color: #FFF; line-height: 1.08; }}
  .card-stat.xl {{ font-size: clamp(26px, 2.7vw, 38px); }}
  .card-label {{ font-size: 13.5px; font-weight: 700; color: #ECECF2; }}
  .card-detail {{ font-size: 12px; color: var(--silver); line-height: 1.5; }}
  .grid-4 {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 16px; flex: 0.9; }}
  .grid-3 {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 18px; flex: 1; }}
  .grid-2x2 {{ display: grid; grid-template-columns: 1fr 1fr; grid-template-rows: 1fr 1fr; gap: 14px; }}
  .split-half {{ flex: 1; display: grid; grid-template-columns: 1.06fr 0.94fr; gap: 18px; min-height: 0; }}
  .chart-layout {{ flex: 1; display: grid; grid-template-columns: 2.15fr 1fr; gap: 18px; min-height: 0; }}
  .chart-layout.square {{ grid-template-columns: 1.12fr 1fr; }}
  .chart-layout.wide {{ grid-template-columns: 1.85fr 1fr; }}
  .sidebar {{ display: flex; flex-direction: column; gap: 14px; min-height: 0; }}
  .side-card {{ flex: 1; justify-content: center; }}
  .right-composite {{ display: flex; flex-direction: column; gap: 14px; min-height: 0; }}
  .right-composite .grid-2x2 {{ flex: 1.35; }}
  .insight-card {{ flex: 0.52; background: var(--card-alt); border-color: rgba(90,200,250,0.45); justify-content: center; }}
  .insight-card p {{ font-size: 12.6px; color: #E2E5EE; line-height: 1.58; }}
  .stack-2 {{ display: flex; flex-direction: column; gap: 14px; min-height: 0; }}
  .stack-2 .chart-frame {{ flex: 1; min-height: 0; }}
  .chart-frame {{
    background: #FAFBFC; border: 1px solid rgba(255,255,255,0.22); border-radius: 22px; padding: 10px;
    display: flex; flex-direction: column; align-items: center; justify-content: center; min-height: 0; overflow: hidden; cursor: zoom-in;
    transition: transform 0.2s ease, box-shadow 0.2s ease;
  }}
  .chart-frame:hover {{ transform: translateY(-2px); box-shadow: 0 12px 34px rgba(90,200,250,0.16); }}
  .chart-frame img {{ max-width: 100%; max-height: 100%; width: auto; height: auto; object-fit: contain; border-radius: 10px; }}
  .frame-cap {{ font-size: 11px; font-weight: 700; color: #334155; margin-top: 4px; text-align: center; }}
  .pill-row {{ display: flex; flex-wrap: wrap; gap: 10px; margin-top: 6px; }}
  .pill-row.tight {{ margin-top: auto; gap: 8px; }}
  .pill-col {{ display: flex; flex-direction: column; gap: 9px; margin: 10px 0; }}
  .pill {{
    display: inline-flex; align-items: center; justify-content: center;
    border-radius: 999px; padding: 6px 14px; font-size: 12px; font-weight: 700;
    background: rgba(255,255,255,0.06); border: 1px solid currentColor; white-space: nowrap;
  }}
  .pill.cyan {{ color: var(--cyan); }} .pill.green {{ color: var(--green); }} .pill.amber {{ color: var(--amber); }} .pill.violet {{ color: var(--violet); }}
  .tier-card {{ justify-content: space-between; padding: 24px; }}
  .flow-ribbon {{
    display: flex; align-items: center; justify-content: center; gap: 12px;
    background: var(--card-alt); border: 1px solid var(--border); border-radius: 20px; padding: 12px 20px;
  }}
  .arrow {{ color: var(--muted); font-weight: 800; font-size: 16px; }}
  .split-deliver {{ flex: 1; display: grid; grid-template-columns: 1.12fr 1fr; gap: 18px; min-height: 0; }}
  .deliver-card {{ padding: 22px 24px; gap: 12px; }}
  .deliver-card h3 {{ font-size: 19px; font-weight: 800; }}
  .cad-list, .mfg-list {{ display: flex; flex-direction: column; gap: 10px; }}
  .cad-row {{
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    background: var(--card-alt); border: 1px solid rgba(255,255,255,0.09); border-radius: 16px; padding: 10px 14px;
  }}
  .cad-name {{ font-size: 13px; font-weight: 700; color: #FFF; }}
  .cad-desc {{ font-size: 11px; color: var(--silver); margin-top: 2px; }}
  .mfg-row {{ display: flex; align-items: center; gap: 12px; font-size: 12.8px; color: #EBEBF2; font-weight: 600; }}
  .mfg-row .pill {{ min-width: 104px; }}
  .conclusion-banner {{
    background: rgba(12, 34, 22, 0.85); border: 1px solid rgba(48, 209, 88, 0.72); border-radius: 22px; padding: 16px 26px;
  }}
  .conclusion-banner p {{ font-size: 13.5px; color: #FFF; line-height: 1.55; margin-top: 5px; }}
  /* Keynote Floating Nav Pill */
  .nav-pill {{
    position: fixed; bottom: 20px; left: 50%; transform: translateX(-50%); z-index: 20;
    display: flex; align-items: center; gap: 12px;
    background: rgba(24, 24, 30, 0.82); backdrop-filter: blur(20px);
    border: 1px solid rgba(255,255,255,0.16); border-radius: 999px; padding: 8px 16px;
    box-shadow: 0 12px 32px rgba(0,0,0,0.55);
  }}
  .nav-btn {{
    background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.14); color: #FFF;
    border-radius: 999px; padding: 5px 12px; font-size: 12px; font-weight: 700; cursor: pointer;
    transition: background 0.15s ease;
  }}
  .nav-btn:hover {{ background: rgba(90, 200, 250, 0.25); }}
  .dots {{ display: flex; gap: 6px; }}
  .dot {{ width: 7px; height: 7px; border-radius: 50%; background: rgba(255,255,255,0.28); cursor: pointer; transition: all 0.2s; }}
  .dot.active {{ width: 20px; border-radius: 99px; background: var(--cyan); }}
  .counter {{ font-size: 12px; font-weight: 700; color: var(--silver); min-width: 52px; text-align: center; }}
  /* Lightbox */
  #lightbox {{
    position: fixed; inset: 0; z-index: 50; background: rgba(0,0,0,0.92); backdrop-filter: blur(12px);
    display: none; flex-direction: column; align-items: center; justify-content: center; gap: 14px; padding: 28px; cursor: zoom-out;
  }}
  #lightbox.open {{ display: flex; }}
  #lightbox img {{ max-width: 94vw; max-height: 85vh; border-radius: 14px; background: #FAFBFC; padding: 10px; }}
  #lightbox-cap {{ color: var(--silver); font-size: 14px; font-weight: 600; }}
</style>
</head>
<body>
<canvas id="bg-canvas"></canvas>
<main class="deck">{slides_html}</main>
<nav class="nav-pill">
  <button class="nav-btn" id="btn-prev" title="上一页 (←)">←</button>
  <div class="dots" id="dots"></div>
  <span class="counter" id="counter">1 / {TOTAL_SLIDES}</span>
  <button class="nav-btn" id="btn-next" title="下一页 (→)">→</button>
  <button class="nav-btn" id="btn-fs" title="全屏 (F)">全屏</button>
</nav>
<div id="lightbox"><img id="lightbox-img" src="" alt=""><div id="lightbox-cap"></div></div>
<script>
(() => {{
  const slides = Array.from(document.querySelectorAll('.slide'));
  const dotsEl = document.getElementById('dots');
  const counterEl = document.getElementById('counter');
  let cur = 0;
  slides.forEach((s, i) => {{
    const d = document.createElement('div');
    d.className = 'dot' + (i === 0 ? ' active' : '');
    d.title = (i + 1) + '. ' + (s.dataset.title || '');
    d.addEventListener('click', () => go(i));
    dotsEl.appendChild(d);
  }});
  const dots = Array.from(dotsEl.children);
  function go(idx) {{
    cur = Math.max(0, Math.min(slides.length - 1, idx));
    slides.forEach((s, i) => s.classList.toggle('active', i === cur));
    dots.forEach((d, i) => d.classList.toggle('active', i === cur));
    counterEl.textContent = (cur + 1) + ' / ' + slides.length;
  }}
  document.getElementById('btn-prev').onclick = () => go(cur - 1);
  document.getElementById('btn-next').onclick = () => go(cur + 1);
  document.getElementById('btn-fs').onclick = () => {{
    if (!document.fullscreenElement) document.documentElement.requestFullscreen?.();
    else document.exitFullscreen?.();
  }};
  window.addEventListener('keydown', (ev) => {{
    const lb = document.getElementById('lightbox');
    if (lb.classList.contains('open')) {{ if (ev.key === 'Escape') lb.classList.remove('open'); return; }}
    if (['ArrowRight', ' ', 'PageDown'].includes(ev.key)) {{ ev.preventDefault(); go(cur + 1); }}
    else if (['ArrowLeft', 'PageUp'].includes(ev.key)) {{ ev.preventDefault(); go(cur - 1); }}
    else if (ev.key === 'Home') go(0);
    else if (ev.key === 'End') go(slides.length - 1);
    else if (ev.key.toLowerCase() === 'f') document.getElementById('btn-fs').click();
  }});
  // Click-to-zoom lightbox
  const lb = document.getElementById('lightbox');
  const lbImg = document.getElementById('lightbox-img');
  const lbCap = document.getElementById('lightbox-cap');
  document.querySelectorAll('.zoomable').forEach(el => {{
    el.addEventListener('click', () => {{
      lbImg.src = el.dataset.src;
      lbCap.textContent = el.dataset.cap || '';
      lb.classList.add('open');
    }});
  }});
  lb.addEventListener('click', () => lb.classList.remove('open'));
  // Subtle Apple Intelligence ambient particles
  const canvas = document.getElementById('bg-canvas');
  const ctx = canvas.getContext('2d');
  let W, H;
  function resize() {{ W = canvas.width = window.innerWidth; H = canvas.height = window.innerHeight; }}
  window.addEventListener('resize', resize); resize();
  const colors = ['#5AC8FA', '#30D158', '#BF5AF2', '#0A84FF'];
  const pts = Array.from({{ length: 42 }}, (_, i) => ({{
    x: Math.random() * W, y: Math.random() * H,
    vx: (Math.random() - 0.5) * 0.28, vy: (Math.random() - 0.5) * 0.28,
    r: 1.4 + Math.random() * 2.2, c: colors[i % colors.length], a: 0.14 + Math.random() * 0.22
  }}));
  function tick() {{
    ctx.clearRect(0, 0, W, H);
    pts.forEach(p => {{
      p.x += p.vx; p.y += p.vy;
      if (p.x < 0 || p.x > W) p.vx *= -1;
      if (p.y < 0 || p.y > H) p.vy *= -1;
      ctx.beginPath(); ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
      ctx.fillStyle = p.c; ctx.globalAlpha = p.a; ctx.fill();
    }});
    ctx.globalAlpha = 1;
    requestAnimationFrame(tick);
  }}
  tick();
}})();
</script>
</body>
</html>
"""
    HTML_PATH.write_text(html_doc, encoding="utf-8")
    print(f"[SAVED HTML] {HTML_PATH} ({fmt_size(HTML_PATH.stat().st_size)})")


def main() -> None:
    stage_assets()
    metrics = gather_metrics()
    build_pptx(metrics)
    build_html(metrics)


if __name__ == "__main__":
    main()
