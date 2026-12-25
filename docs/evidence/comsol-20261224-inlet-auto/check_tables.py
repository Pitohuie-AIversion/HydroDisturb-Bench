"""Cross-check the published summaries from the portable data tables (no MPH)."""

import csv
from pathlib import Path

import numpy as np

root = Path(__file__).resolve().parent


def load(name):
    with (root / f"{name}.csv").open(encoding="utf-8-sig") as stream:
        return list(csv.DictReader(stream))


def vec(rows, key):
    return np.array([float(r[key]) for r in rows])


def check(actual, expected):
    np.testing.assert_allclose(actual, np.asarray(expected, dtype=float), rtol=2e-11, atol=1e-14)


def rel(dif, ref):
    return 100 * np.linalg.norm(dif) / np.linalg.norm(ref)


series = load("series")
frames = load("frames")
pairs = load("pairs")
windows = load("windows")
zones = load("zones")
jobs = load("jobs")
seams = load("seams")
cases = {s["case"] for s in jobs}
assert len(cases) == 11 and len(jobs) == 17 and len(pairs) == 28 and len(seams) == 5
assert len({r["job_id"] for r in jobs}) == len(cases)
assert all(r["status"] == "succeeded" for r in jobs)
assert len(series) == 161 * (len(cases) + 3) and len(frames) == 161 * len(pairs)
assert len({(r["model"], r["reference"]) for r in pairs}) == len(pairs)
t = np.arange(161) / 4000
p = {}
f = {}
for name in cases | {"m8", "half", "i4f"}:
    sub = [r for r in series if r["model"] == name]
    check(vec(sub, "time_s"), t)
    p[name] = vec(sub, "pressure_Pa")
    f[name] = np.column_stack([vec(sub, "force_lower_N_m"), vec(sub, "force_upper_N_m")])
    check(vec(sub, "velocity_m_s"), vec(sub, "outlet_m_s"))
    check(vec(sub, "target_m_s"), 0.01 * (1 + 0.05 * np.sin(2 * np.pi * t / 0.04)))
for s in seams:
    check(float(s["inlet_after_Pa"]) - float(s["inlet_before_Pa"]), s["inlet_jump_Pa"])
    check(p[s["model"]][80], s["inlet_before_Pa"])
for pair in pairs:
    a, b = pair["model"], pair["reference"]

    def same(rows):
        return [r for r in rows if (r["model"], r["reference"]) == (a, b)]

    h = same(frames)
    check(vec(h, "t_s"), t)
    dp = p[a] - p[b]
    check(dp, vec(h, "pressure_difference_Pa"))
    check(rel(dp[1:], p[b][1:]), pair["pressure_pct"])
    check(rel(dp[10::10], p[b][10::10]), pair["pressure_16_pct"])
    check(rel((f[a] - f[b])[1:], f[b][1:]), pair["force_pct"])
    check(np.max(abs(dp[1:])), pair["pressure_max_abs_Pa"])
    check(t[1 + np.argmax(abs(dp[1:]))] * 1000, pair["pressure_max_t_ms"])
    wx = same(windows)
    assert len(wx) == 6
    e = vec(h, "wall_shear_rms_Pa") ** 2
    for w in wx:
        idx = np.flatnonzero(
            (t * 1000 >= float(w["start_ms"]) - 1e-10) & (t * 1000 <= float(w["end_ms"]) + 1e-10)
        )
        assert idx.size == int(w["count"])
        check(rel(dp[idx], p[b][idx]), w["pressure_pct"])
        check(100 * np.sum(e[idx]) / np.sum(e[1:]), w["wall_squared_share_pct"])
    reg = same(zones)
    if reg:
        assert len(reg) == 4
        check(vec(reg, "squared_share_pct").sum(), 100)
        check(float(reg[0]["relative_pct"]), pair["inlet_shear_pct"])
        check(float(reg[2]["relative_pct"]), pair["middle_shear_pct"])
print(
    f"Checked {len(pairs)} comparisons, {len(windows)} time windows, {len(zones)} zones and {len(seams)} restart seams."
)
