"""MCP App interactive dashboard UI resource (ui://comsol-mcp/dashboard) and telemetry aggregator."""

from __future__ import annotations

import base64
import ctypes
import html
import json
import math
import os
import shutil
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .compatibility import PROFILE_64, ComsolVersionProfile
from .errors import InvalidParameterError
from .file_transactions import is_pid_alive
from .jobs import ACTIVE, JOB_ID, control, current, read, root_for_profile
from .safety import run_guarded
from .watchdog import SolverLogWatchdog

DASHBOARD_URI = "ui://comsol-mcp/dashboard"
DASHBOARD_MIME_TYPE = "text/html;profile=mcp-app"

DEFAULT_SLOT_TOPOLOGY: tuple[dict[str, Any], ...] = (
    {"slot_id": "slot_0_a", "numa_node": 0, "threads": 16},
    {"slot_id": "slot_0_b", "numa_node": 0, "threads": 16},
    {"slot_id": "slot_1_a", "numa_node": 1, "threads": 16},
    {"slot_id": "slot_1_b", "numa_node": 1, "threads": 16},
)

MAX_THUMBNAIL_RAW_BYTES = 22_000
MAX_TOTAL_THUMBNAIL_BYTES = 26_000
RAM_CRITICAL_GB = 30.0
DISK_CRITICAL_GB = 40.0
DISK_WARNING_GB = 80.0


def _read_host_memory_bytes() -> tuple[int | None, int | None]:
    """Return ``(free_bytes, total_bytes)`` of physical RAM without external dependencies."""
    if os.name == "nt":
        try:

            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_uint32),
                    ("dwMemoryLoad", ctypes.c_uint32),
                    ("ullTotalPhys", ctypes.c_uint64),
                    ("ullAvailPhys", ctypes.c_uint64),
                    ("ullTotalPageFile", ctypes.c_uint64),
                    ("ullAvailPageFile", ctypes.c_uint64),
                    ("ullTotalVirtual", ctypes.c_uint64),
                    ("ullAvailVirtual", ctypes.c_uint64),
                    ("ullAvailExtendedVirtual", ctypes.c_uint64),
                ]

            stat_ex = _MemoryStatusEx(dwLength=ctypes.sizeof(_MemoryStatusEx))
            fn = ctypes.WinDLL("kernel32").GlobalMemoryStatusEx
            fn.argtypes = [ctypes.POINTER(_MemoryStatusEx)]
            fn.restype = ctypes.c_int
            if fn(ctypes.byref(stat_ex)) and stat_ex.ullTotalPhys > 0:
                return int(stat_ex.ullAvailPhys), int(stat_ex.ullTotalPhys)
        except Exception:
            pass
    elif sys.platform.startswith("linux"):
        try:
            mem_total = None
            mem_avail = None
            with Path("/proc/meminfo").open(encoding="ascii") as stream:
                for line in stream:
                    if line.startswith("MemTotal:"):
                        mem_total = int(line.split()[1]) * 1024
                    elif line.startswith("MemAvailable:"):
                        mem_avail = int(line.split()[1]) * 1024
            if mem_avail is not None and mem_total is not None:
                return mem_avail, mem_total
        except Exception:
            pass
    try:
        import psutil  # type: ignore[import-not-found]

        vm = psutil.virtual_memory()
        return int(vm.available), int(vm.total)
    except Exception:
        return None, None


def _resolve_disk_probe_path(profile: ComsolVersionProfile) -> Path:
    env_drive = os.environ.get("HYDRO_CFD_DRIVE", "").strip()
    if env_drive:
        p = Path(env_drive)
        if p.exists():
            return p
    job_root = root_for_profile(profile)
    cur = job_root
    while not cur.exists() and cur.parent != cur:
        cur = cur.parent
    return cur if cur.exists() else Path.cwd()


def collect_host_resources(profile: ComsolVersionProfile = PROFILE_64) -> dict[str, Any]:
    """Collect host RAM and disk health metrics and evaluate CFD guardrail status."""
    free_ram_b, total_ram_b = _read_host_memory_bytes()
    free_ram_gb = round(free_ram_b / (1024**3), 2) if free_ram_b is not None else None
    total_ram_gb = round(total_ram_b / (1024**3), 2) if total_ram_b is not None else None
    used_ram_pct = (
        round((1.0 - free_ram_b / total_ram_b) * 100.0, 1)
        if free_ram_b is not None and total_ram_b
        else None
    )

    probe_path = _resolve_disk_probe_path(profile)
    drive_label = probe_path.anchor or str(probe_path)
    try:
        usage = shutil.disk_usage(probe_path)
        free_disk_gb = round(usage.free / (1024**3), 2)
        total_disk_gb = round(usage.total / (1024**3), 2)
        used_disk_pct = round((usage.used / usage.total) * 100.0, 1) if usage.total else None
    except OSError:
        free_disk_gb = None
        total_disk_gb = None
        used_disk_pct = None

    alerts: list[str] = []
    status = "PASS"
    if free_ram_gb is not None and free_ram_gb < RAM_CRITICAL_GB:
        status = "CRITICAL"
        alerts.append(f"Free RAM {free_ram_gb:.1f} GB < {RAM_CRITICAL_GB:.0f} GB guardrail")
    if free_disk_gb is not None:
        if free_disk_gb < DISK_CRITICAL_GB:
            status = "CRITICAL"
            alerts.append(f"Free disk on {drive_label} {free_disk_gb:.1f} GB < {DISK_CRITICAL_GB:.0f} GB halt threshold")
        elif free_disk_gb < DISK_WARNING_GB:
            if status == "PASS":
                status = "WARNING"
            alerts.append(f"Free disk on {drive_label} {free_disk_gb:.1f} GB < {DISK_WARNING_GB:.0f} GB warning threshold")

    return {
        "guardrail_status": status,
        "alerts": alerts,
        "free_ram_gb": free_ram_gb,
        "total_ram_gb": total_ram_gb,
        "used_ram_pct": used_ram_pct,
        "ram_critical_gb": RAM_CRITICAL_GB,
        "drive": drive_label,
        "free_disk_gb": free_disk_gb,
        "total_disk_gb": total_disk_gb,
        "used_disk_pct": used_disk_pct,
        "disk_warning_gb": DISK_WARNING_GB,
        "disk_critical_gb": DISK_CRITICAL_GB,
    }


def _normalize_slot(slot_id: str, numa_node: int, threads: int, raw: dict[str, Any] | None) -> dict[str, Any]:
    now = time.time()
    if not isinstance(raw, dict):
        raw = {}
    pid = raw.get("pid")
    occupied = bool(raw.get("occupied", bool(raw.get("job_id") or pid)))
    pid_alive = is_pid_alive(pid) if occupied and isinstance(pid, int) and pid > 0 else None
    started_at = raw.get("started_at") or raw.get("acquired_at")
    elapsed_s = raw.get("elapsed_s")
    if elapsed_s is None and occupied and isinstance(started_at, (int, float)):
        elapsed_s = round(max(0.0, now - float(started_at)), 1)
    return {
        "slot_id": slot_id,
        "numa_node": int(raw.get("numa_node", numa_node)),
        "threads": int(raw.get("threads", threads)),
        "occupied": occupied,
        "comsol_version": raw.get("comsol_version") if occupied else None,
        "job_id": raw.get("job_id") if occupied else None,
        "pid": pid if occupied else None,
        "pid_alive": pid_alive,
        "breakaway_verified": bool(raw.get("breakaway_verified", False)) if occupied else False,
        "elapsed_s": elapsed_s if occupied else None,
    }


def collect_numa_slots() -> list[dict[str, Any]]:
    """Read the host-wide 4-slot NUMA occupancy from ``scheduler`` or ``slots.json``."""
    raw_by_id: dict[str, dict[str, Any]] = {}

    # 1. Try optional M4 scheduler module first
    try:
        from . import scheduler as _sched

        for fn_name in ("get_slots_snapshot", "list_slots", "read_slots", "get_scheduler_status"):
            fn = getattr(_sched, fn_name, None)
            if callable(fn):
                data = fn()
                if isinstance(data, dict):
                    slots_val = data.get("slots", data)
                    if isinstance(slots_val, dict):
                        raw_by_id = {k: v for k, v in slots_val.items() if isinstance(v, dict)}
                    elif isinstance(slots_val, list):
                        raw_by_id = {
                            str(item["slot_id"]): item
                            for item in slots_val
                            if isinstance(item, dict) and "slot_id" in item
                        }
                elif isinstance(data, list):
                    raw_by_id = {
                        str(item["slot_id"]): item
                        for item in data
                        if isinstance(item, dict) and "slot_id" in item
                    }
                if raw_by_id:
                    break
    except ImportError:
        pass
    except Exception:
        pass

    # 2. Fallback to reading shared ~/.comsol_mcp/scheduler/slots.json directly
    if not raw_by_id:
        sched_dir_env = os.environ.get("COMSOL_MCP_SCHEDULER_DIR", "").strip()
        sched_dir = Path(sched_dir_env) if sched_dir_env else Path.home() / ".comsol_mcp" / "scheduler"
        slots_file = sched_dir / "slots.json"
        if slots_file.is_file() and not slots_file.is_symlink():
            try:
                loaded = json.loads(slots_file.read_text(encoding="utf-8"))
                slot_map = loaded.get("slots", loaded) if isinstance(loaded, dict) else {}
                if isinstance(slot_map, dict):
                    raw_by_id = {k: v for k, v in slot_map.items() if isinstance(v, dict)}
                elif isinstance(slot_map, list):
                    raw_by_id = {
                        str(item["slot_id"]): item
                        for item in slot_map
                        if isinstance(item, dict) and "slot_id" in item
                    }
            except (OSError, json.JSONDecodeError):
                pass

    return [
        _normalize_slot(
            spec["slot_id"],
            spec["numa_node"],
            spec["threads"],
            raw_by_id.get(spec["slot_id"]),
        )
        for spec in DEFAULT_SLOT_TOPOLOGY
    ]


def collect_jobs_telemetry(
    profile: ComsolVersionProfile = PROFILE_64,
    *,
    max_jobs: int = 12,
    max_points: int = 200,
) -> list[dict[str, Any]]:
    """Collect active and recent jobs from *profile*'s job root with downsampled watchdog curves."""
    job_root = root_for_profile(profile)
    if not job_root.is_dir():
        return []

    entries: list[tuple[int, Path]] = []
    for state_path in job_root.glob("*/state.json"):
        d = state_path.parent
        if not JOB_ID.fullmatch(d.name) or d.is_symlink() or state_path.is_symlink():
            continue
        try:
            mtime_ns = state_path.lstat().st_mtime_ns
        except OSError:
            mtime_ns = 0
        entries.append((mtime_ns, d))

    entries.sort(key=lambda item: item[0], reverse=True)
    jobs_out: list[dict[str, Any]] = []
    now = time.time()

    for _, d in entries[:max_jobs]:
        try:
            with control(d):
                try:
                    j = current(d)
                except Exception:
                    j = read(d)
        except Exception:
            continue

        progress_name = j.get("progress_file")
        log_path = d / progress_name if isinstance(progress_name, str) and progress_name else None
        wd_eval: dict[str, Any] | None = None
        if log_path is not None and log_path.is_file() and not log_path.is_symlink():
            try:
                st = log_path.stat()
                if stat.S_ISREG(st.st_mode):
                    wd = SolverLogWatchdog()
                    wd.update_from_file(log_path)
                    wd_eval = wd.evaluate(
                        last_activity_epoch=st.st_mtime,
                        now_epoch=now,
                        is_active=j.get("state") in ACTIVE,
                        max_points=max_points,
                    )
            except OSError:
                wd_eval = None

        launched_at = j.get("launched_at") or j.get("created_at")
        elapsed_s = None
        if isinstance(launched_at, (int, float)):
            end_ts = now if j.get("state") in ACTIVE else float(j.get("updated_at", now))
            elapsed_s = round(max(0.0, end_ts - float(launched_at)), 1)

        curve = (
            {
                "times": wd_eval["times"],
                "dt_history": wd_eval["dt_history"],
                "residuals": wd_eval["residuals"],
                "nl_iters": wd_eval["nl_iters"],
            }
            if wd_eval
            else {"times": [], "dt_history": [], "residuals": [], "nl_iters": []}
        )

        jobs_out.append(
            {
                "job_id": j.get("job_id", d.name),
                "state": j.get("state"),
                "phase": j.get("phase"),
                "comsol_major_version": j.get("comsol_major_version") or profile.version,
                "output_model": j.get("output_model"),
                "completed": len(j.get("checkpoints", [])),
                "total": len(j.get("plan", [])),
                "updated_at": j.get("updated_at"),
                "elapsed_s": elapsed_s,
                "current_t": wd_eval["latest_time_s"] if wd_eval else None,
                "dt": wd_eval["latest_dt_s"] if wd_eval else None,
                "latest_residual": wd_eval["latest_residual"] if wd_eval else None,
                "watchdog_status": (
                    wd_eval["watchdog_status"]
                    if wd_eval
                    else (j.get("watchdog_status") or "OK")
                ),
                "alerts": wd_eval["alerts"] if wd_eval else (j.get("watchdog_alerts") or []),
                "convergence": curve,
            }
        )
    return jobs_out


def collect_contour_previews(
    profile: ComsolVersionProfile = PROFILE_64,
    *,
    max_previews: int = 8,
) -> list[dict[str, Any]]:
    """Collect recent exported PNG contour/preview artifacts safely within thumbnail budgets."""
    search_dirs: list[Path] = []
    job_root = root_for_profile(profile)
    if job_root.is_dir():
        search_dirs.append(job_root)

    extra = os.environ.get("COMSOL_MCP_PREVIEW_DIRS", "").strip()
    if extra:
        for entry in extra.split(os.pathsep):
            entry = entry.strip()
            if entry:
                p = Path(entry)
                if p.is_dir():
                    search_dirs.append(p)
    else:
        for candidate in (Path.cwd() / "reports", Path.cwd() / "exports"):
            if candidate.is_dir():
                search_dirs.append(candidate)

    candidates: list[tuple[int, Path]] = []
    seen: set[Path] = set()
    for base in search_dirs:
        try:
            for png in base.rglob("*.png"):
                if png.is_symlink():
                    continue
                resolved = png.resolve()
                if resolved in seen:
                    continue
                st = os.lstat(resolved)
                if not stat.S_ISREG(st.st_mode):
                    continue
                seen.add(resolved)
                candidates.append((st.st_mtime_ns, resolved))
        except OSError:
            continue

    candidates.sort(key=lambda item: item[0], reverse=True)
    previews: list[dict[str, Any]] = []
    total_b64_bytes = 0

    for _, png_path in candidates[:max_previews]:
        try:
            st = png_path.stat()
            size_bytes = int(st.st_size)
            item: dict[str, Any] = {
                "name": png_path.name,
                "path": str(png_path),
                "size_bytes": size_bytes,
                "updated_at": st.st_mtime,
                "thumbnail_base64": None,
            }
            if size_bytes <= MAX_THUMBNAIL_RAW_BYTES:
                raw = png_path.read_bytes()
                b64 = base64.b64encode(raw).decode("ascii")
                if total_b64_bytes + len(b64) <= MAX_TOTAL_THUMBNAIL_BYTES:
                    item["thumbnail_base64"] = b64
                    total_b64_bytes += len(b64)
                else:
                    item["thumbnail_omitted_reason"] = "total_thumbnail_budget_reached"
            else:
                item["thumbnail_omitted_reason"] = "exceeds_32kb_limit"
            previews.append(item)
        except OSError:
            continue
    return previews


def _svg_polyline(xs: list[float], ys: list[float], width: int, height: int, pad: int = 16) -> str:
    if not xs or not ys:
        return ""
    n = min(len(xs), len(ys))
    xs = xs[:n]
    ys = ys[:n]
    x_min, x_max = min(xs), max(xs)
    y_min, y_max = min(ys), max(ys)
    dx = (x_max - x_min) or 1.0
    dy = (y_max - y_min) or 1.0
    inner_w = max(1, width - 2 * pad)
    inner_h = max(1, height - 2 * pad)
    pts: list[str] = []
    for x_v, y_v in zip(xs, ys, strict=True):
        px = pad + ((x_v - x_min) / dx) * inner_w
        py = height - pad - ((y_v - y_min) / dy) * inner_h
        pts.append(f"{px:.1f},{py:.1f}")
    return " ".join(pts)


def _extract_alert_message(alerts: Any) -> str:
    if isinstance(alerts, str):
        return alerts or "Anomaly detected"
    if isinstance(alerts, dict):
        return str(alerts.get("message") or alerts.get("code") or "Anomaly detected")
    if isinstance(alerts, (list, tuple)) and alerts:
        first = alerts[0]
        if isinstance(first, dict):
            return str(first.get("message") or first.get("code") or "Anomaly detected")
        if first is not None:
            return str(first)
    return "Anomaly detected"


def render_dashboard_html(snapshot: dict[str, Any]) -> str:
    """Render a zero-CDN, self-contained interactive HTML5/SVG/JS dashboard for COMSOL MCP."""
    embed_snapshot = dict(snapshot)
    embed_snapshot.pop("html", None)
    if isinstance(embed_snapshot.get("contour_previews"), list):
        embed_snapshot["contour_previews"] = [
            {k: v for k, v in item.items() if k != "thumbnail_base64"}
            if isinstance(item, dict)
            else item
            for item in embed_snapshot["contour_previews"]
        ]
    safe_json = json.dumps(
        embed_snapshot, ensure_ascii=False, separators=(",", ":"), default=str
    ).replace("</", "<\\/")

    slots = [s for s in (snapshot.get("slots") or []) if isinstance(s, dict)]
    res = snapshot.get("resources") if isinstance(snapshot.get("resources"), dict) else {}
    jobs = [j for j in (snapshot.get("jobs") or []) if isinstance(j, dict)]
    previews = [p for p in (snapshot.get("contour_previews") or []) if isinstance(p, dict)]
    version = html.escape(str(snapshot.get("comsol_version", "6.4")))
    guard_status = html.escape(str(res.get("guardrail_status", "PASS")))

    # Build initial server-side SVG convergence curves for the first job with data
    primary_job = next(
        (
            j
            for j in jobs
            if isinstance(j.get("convergence"), dict)
            and (j["convergence"].get("times") or j["convergence"].get("residuals"))
        ),
        jobs[0] if jobs else None,
    )
    conv = (primary_job or {}).get("convergence") or {}
    raw_times = [float(v) for v in (conv.get("times") or []) if isinstance(v, (int, float)) and math.isfinite(v)]
    raw_res = [
        math.log10(max(abs(float(v)), 1e-16))
        for v in (conv.get("residuals") or [])
        if isinstance(v, (int, float)) and math.isfinite(v)
    ]

    t_pts = _svg_polyline(list(range(len(raw_times))), raw_times, 420, 150) if raw_times else ""
    r_pts = _svg_polyline(list(range(len(raw_res))), raw_res, 420, 150) if raw_res else ""

    slot_cards = []
    for s in slots:
        occ = bool(s.get("occupied"))
        cls = "slot occ" if occ else "slot idle"
        badge = "RUNNING" if occ else "IDLE"
        meta = (
            f"COMSOL {html.escape(str(s.get('comsol_version') or '-'))} | "
            f"Job {html.escape(str(s.get('job_id') or '-'))[:10]} | "
            f"PID {html.escape(str(s.get('pid') or '-'))} | "
            f"Breakaway={'YES' if s.get('breakaway_verified') else 'NO'}"
            if occ
            else f"NUMA {html.escape(str(s.get('numa_node', 0)))} | {html.escape(str(s.get('threads', 16)))} threads ready"
        )
        slot_cards.append(
            f'<div class="{cls}">'
            f'<div class="slot-hd"><span>{html.escape(str(s.get("slot_id")))}</span>'
            f'<span class="tag">{badge}</span></div>'
            f'<div class="slot-meta">{meta}</div></div>'
        )

    free_ram = res.get("free_ram_gb")
    total_ram = res.get("total_ram_gb")
    ram_pct = res.get("used_ram_pct") or 0
    free_disk = res.get("free_disk_gb")
    total_disk = res.get("total_disk_gb")
    disk_pct = res.get("used_disk_pct") or 0

    alerts_html = "".join(
        f'<div class="alert warn">{html.escape(_extract_alert_message(a))}</div>'
        for a in (res.get("alerts") or [])
    )
    for j in jobs:
        if j.get("watchdog_status") in ("ALERT", "DIVERGED", "STALLED"):
            alert_msg = _extract_alert_message(j.get("alerts"))
            alerts_html += (
                f'<div class="alert crit">[{html.escape(str(j.get("watchdog_status")))}] '
                f'Job {html.escape(str(j.get("job_id"))[:12])}: '
                f'{html.escape(alert_msg)}</div>'
            )

    job_rows = []
    for j in jobs[:12]:
        wd_st = html.escape(str(j.get("watchdog_status") or "OK"))
        job_rows.append(
            f"<tr><td>{html.escape(str(j.get('job_id'))[:12])}</td>"
            f"<td>{html.escape(str(j.get('state') or '-'))}</td>"
            f"<td>{html.escape(str(j.get('current_t') if j.get('current_t') is not None else '-'))}</td>"
            f"<td>{html.escape(str(j.get('dt') if j.get('dt') is not None else '-'))}</td>"
            f"<td>{html.escape(str(j.get('latest_residual') if j.get('latest_residual') is not None else '-'))}</td>"
            f'<td><span class="wd-{wd_st.lower()}">{wd_st}</span></td></tr>'
        )

    gallery_cards = []
    for p in previews:
        b64 = p.get("thumbnail_base64")
        img_tag = (
            f'<img src="data:image/png;base64,{b64}" alt="{html.escape(str(p.get("name")))}"/>'
            if b64
            else '<div class="thumb-ph">Preview &gt; 32 KB (click path)</div>'
        )
        gallery_cards.append(
            f'<div class="pv">{img_tag}<div class="pv-cap" title="{html.escape(str(p.get("path")))}">'
            f'{html.escape(str(p.get("name")))} ({html.escape(str(p.get("size_bytes")))} B)</div></div>'
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>COMSOL MCP Telemetry Dashboard</title>
<style>
:root{{--bg:#0f172a;--card:#1e293b;--bd:#334155;--tx:#e2e8f0;--mut:#94a3b8;--ok:#22c55e;--warn:#f59e0b;--crit:#ef4444;--acc:#38bdf8}}
*{{box-sizing:border-box}}body{{margin:0;padding:14px;background:var(--bg);color:var(--tx);font:13px/1.45 system-ui,-apple-system,sans-serif}}
h1{{margin:0 0 10px;font-size:16px;display:flex;justify-content:space-between;align-items:center}}
.grid{{display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));margin-bottom:10px}}
.card{{background:var(--card);border:1px solid var(--bd);border-radius:8px;padding:10px}}
.card h2{{margin:0 0 8px;font-size:12px;text-transform:uppercase;letter-spacing:.05em;color:var(--mut)}}
.slots{{display:grid;grid-template-columns:1fr 1fr;gap:8px}}
.slot{{border:1px solid var(--bd);border-radius:6px;padding:8px;background:#0b1220}}.slot.occ{{border-color:var(--acc)}}
.slot-hd{{display:flex;justify-content:space-between;font-weight:600;font-size:12px}}.slot-meta{{font-size:11px;color:var(--mut);margin-top:4px}}
.tag{{font-size:10px;padding:1px 6px;border-radius:999px;background:#334155}}.slot.occ .tag{{background:#0369a1;color:#fff}}
.bar{{height:8px;background:#0b1220;border-radius:999px;overflow:hidden;margin:4px 0 8px}}.fill{{height:100%;background:var(--acc)}}
.alert{{padding:6px 10px;border-radius:6px;margin-bottom:6px;font-size:12px}}.alert.warn{{background:#451a03;border:1px solid var(--warn)}}.alert.crit{{background:#450a0a;border:1px solid var(--crit)}}
svg{{width:100%;height:150px;background:#0b1220;border:1px solid var(--bd);border-radius:6px;display:block}}
table{{width:100%;border-collapse:collapse;font-size:12px}}th,td{{text-align:left;padding:5px 6px;border-bottom:1px solid var(--bd)}}th{{color:var(--mut)}}
.wd-ok{{color:var(--ok)}}.wd-alert{{color:var(--warn)}}.wd-diverged,.wd-stalled{{color:var(--crit);font-weight:700}}
.gallery{{display:grid;grid-template-columns:repeat(auto-fill,minmax(140px,1fr));gap:8px}}
.pv{{background:#0b1220;border:1px solid var(--bd);border-radius:6px;padding:6px}}.pv img{{width:100%;height:84px;object-fit:contain;display:block}}
.thumb-ph{{height:84px;display:flex;align-items:center;justify-content:center;color:var(--mut);font-size:11px;text-align:center}}
.pv-cap{{font-size:10px;color:var(--mut);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin-top:4px}}
.btn{{background:#0284c7;color:#fff;border:0;border-radius:5px;padding:4px 10px;cursor:pointer;font-size:12px}}
</style>
</head>
<body>
<h1><span>COMSOL MCP Telemetry (v{version})</span><span>Guardrail: <b>{guard_status}</b> <button class="btn" id="refreshBtn" type="button">Refresh</button></span></h1>
<div id="alertsBox">{alerts_html}</div>
<div class="grid">
  <div class="card"><h2>4-Slot NUMA Scheduler</h2><div class="slots" id="slotsGrid">{''.join(slot_cards)}</div></div>
  <div class="card"><h2>Host RAM &amp; Disk Guardrails</h2>
    <div>RAM Free: <b>{free_ram if free_ram is not None else '?'} / {total_ram if total_ram is not None else '?'} GB</b> (min 30 GB)</div>
    <div class="bar"><div class="fill" style="width:{min(100, max(0, ram_pct))}%"></div></div>
    <div>Disk ({html.escape(str(res.get('drive', '-')))}) Free: <b>{free_disk if free_disk is not None else '?'} / {total_disk if total_disk is not None else '?'} GB</b> (warn 80 / halt 40 GB)</div>
    <div class="bar"><div class="fill" style="width:{min(100, max(0, disk_pct))}%"></div></div>
  </div>
</div>
<div class="grid">
  <div class="card"><h2>Physical Time t (s)</h2><svg id="svgTime" viewBox="0 0 420 150">{f'<polyline fill="none" stroke="#38bdf8" stroke-width="2" points="{t_pts}"/>' if t_pts else '<text x="16" y="80" fill="#94a3b8" font-size="12">No transient time points yet</text>'}</svg></div>
  <div class="card"><h2>Log10 Residual Convergence</h2><svg id="svgRes" viewBox="0 0 420 150">{f'<polyline fill="none" stroke="#22c55e" stroke-width="2" points="{r_pts}"/>' if r_pts else '<text x="16" y="80" fill="#94a3b8" font-size="12">No residual samples yet</text>'}</svg></div>
</div>
<div class="card" style="margin-bottom:10px"><h2>Active &amp; Recent Jobs</h2>
  <table><thead><tr><th>Job</th><th>State</th><th>t (s)</th><th>dt (s)</th><th>Residual</th><th>Watchdog</th></tr></thead><tbody id="jobsBody">{''.join(job_rows) or '<tr><td colspan="6">No jobs recorded</td></tr>'}</tbody></table>
</div>
<div class="card"><h2>Contour Previews</h2><div class="gallery" id="gallery">{''.join(gallery_cards) or '<div style="color:#94a3b8">No PNG previews found</div>'}</div></div>
<script id="comsol-snapshot-data" type="application/json">{safe_json}</script>
<script>
(function(){{
  var el=document.getElementById("comsol-snapshot-data");
  var state=el?JSON.parse(el.textContent||"{{}}"):{{}};
  function esc(v){{return String(v==null?"":v).replace(/[&<>"']/g,function(c){{return{{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[c];}});}}
  function poly(vals,w,h){{
    var f=vals.filter(function(v){{return typeof v==="number"&&isFinite(v);}});
    if(!f.length)return "";
    var mn=Math.min.apply(null,f),mx=Math.max.apply(null,f),dy=(mx-mn)||1,dx=Math.max(1,f.length-1),pad=16;
    return f.map(function(v,i){{return (pad+(i/dx)*(w-2*pad)).toFixed(1)+","+(h-pad-((v-mn)/dy)*(h-2*pad)).toFixed(1);}}).join(" ");
  }}
  function render(snap){{
    if(!snap||typeof snap!=="object")return;
    state=snap;
    var jobs=snap.jobs||[],j=jobs[0]||{{}},conv=j.convergence||{{}};
    var tp=poly(conv.times||[],420,150),rp=poly((conv.residuals||[]).map(function(v){{return typeof v==="number"&&isFinite(v)?Math.log10(Math.max(Math.abs(v),1e-16)):NaN;}}),420,150);
    document.getElementById("svgTime").innerHTML=tp?'<polyline fill="none" stroke="#38bdf8" stroke-width="2" points="'+tp+'"/>':'<text x="16" y="80" fill="#94a3b8" font-size="12">No transient time points yet</text>';
    document.getElementById("svgRes").innerHTML=rp?'<polyline fill="none" stroke="#22c55e" stroke-width="2" points="'+rp+'"/>':'<text x="16" y="80" fill="#94a3b8" font-size="12">No residual samples yet</text>';
    var rows=jobs.slice(0,12).map(function(r){{return "<tr><td>"+esc(String(r.job_id||"").slice(0,12))+"</td><td>"+esc(r.state)+"</td><td>"+esc(r.current_t)+"</td><td>"+esc(r.dt)+"</td><td>"+esc(r.latest_residual)+"</td><td>"+esc(r.watchdog_status)+"</td></tr>";}}).join("");
    if(rows)document.getElementById("jobsBody").innerHTML=rows;
  }}
  window.addEventListener("message",function(ev){{
    var d=ev&&ev.data;if(!d)return;
    if(d.type==="comsol-mcp:snapshot"&&d.payload)render(d.payload);
    else if(d.method==="ui/notifications/tool-result"&&d.params&&d.params.structuredContent)render(d.params.structuredContent);
    else if(d.slots&&d.resources)render(d);
  }});
  var btn=document.getElementById("refreshBtn");
  if(btn)btn.addEventListener("click",function(){{
    if(window.parent&&window.parent!==window){{
      window.parent.postMessage({{jsonrpc:"2.0",id:Date.now(),method:"tools/call",params:{{name:"get_dashboard_snapshot",arguments:{{include_html:false}}}}}},"*");
    }}
  }});
  window.__COMSOL_MCP_DASHBOARD__={{getState:function(){{return state;}},render:render}};
}})();
</script>
</body>
</html>"""


def get_dashboard_snapshot_impl(
    include_html: bool = False,
    max_points: int = 200,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
) -> dict[str, Any]:
    """Build the full telemetry snapshot for the COMSOL MCP dashboard."""
    if type(include_html) is not bool:
        raise InvalidParameterError("include_html must be a boolean")
    if type(max_points) is not int or not 2 <= max_points <= 2000:
        raise InvalidParameterError("max_points must be an integer between 2 and 2000")

    slots = collect_numa_slots()
    resources = collect_host_resources(profile)
    jobs = collect_jobs_telemetry(profile, max_points=max_points)
    previews = collect_contour_previews(profile)

    snapshot: dict[str, Any] = {
        "status": "SUCCESS",
        "operation": "get_dashboard_snapshot",
        "comsol_version": profile.version,
        "generated_at": time.time(),
        "ui_resource_uri": DASHBOARD_URI,
        "slots": slots,
        "slots_occupied": sum(1 for s in slots if s["occupied"]),
        "slots_total": len(slots),
        "resources": resources,
        "jobs": jobs,
        "contour_previews": previews,
    }
    if include_html:
        snapshot["html"] = render_dashboard_html(snapshot)
    return snapshot


def register_extension(
    mcp: Any,
    server_module: Any,
    profile: ComsolVersionProfile,
    bridge_factory: Callable[[], Any],
) -> dict[str, dict[str, Callable[..., Any]]]:
    """Register ``get_dashboard_snapshot`` tool and ``ui://comsol-mcp/dashboard`` MCP App resource."""
    del server_module, bridge_factory

    def get_dashboard_snapshot(
        include_html: bool = False,
        max_points: int = 200,
    ) -> dict[str, Any]:
        """Return live 4-slot NUMA occupancy, RAM/disk health, job watchdog curves, and contour previews."""
        return run_guarded(
            "get_dashboard_snapshot",
            get_dashboard_snapshot_impl,
            include_html=include_html,
            max_points=max_points,
            profile=profile,
            logger_name=profile.logger_name,
        )

    def get_dashboard_ui() -> str:
        """Render the self-contained MCP App HTML5/SVG dashboard for COMSOL telemetry."""
        snapshot = get_dashboard_snapshot_impl(include_html=False, max_points=200, profile=profile)
        return render_dashboard_html(snapshot)

    mcp.add_tool(
        get_dashboard_snapshot,
        name="get_dashboard_snapshot",
        description=(
            "Aggregate live 4-slot NUMA scheduler occupancy, host RAM/disk guardrails, "
            "solver watchdog convergence curves, and recent PNG contour previews."
        ),
    )
    mcp.resource(
        DASHBOARD_URI,
        name="comsol-mcp-dashboard",
        description="Self-contained interactive HTML5/SVG telemetry dashboard for COMSOL MCP jobs.",
        mime_type=DASHBOARD_MIME_TYPE,
    )(get_dashboard_ui)

    return {
        "tools": {"get_dashboard_snapshot": get_dashboard_snapshot},
        "resources": {DASHBOARD_URI: get_dashboard_ui},
    }


__all__ = [
    "DASHBOARD_MIME_TYPE",
    "DASHBOARD_URI",
    "DEFAULT_SLOT_TOPOLOGY",
    "collect_contour_previews",
    "collect_host_resources",
    "collect_jobs_telemetry",
    "collect_numa_slots",
    "get_dashboard_snapshot_impl",
    "register_extension",
    "render_dashboard_html",
]
