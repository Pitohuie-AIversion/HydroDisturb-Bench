"""Read-only, offline audit of the frozen CFD-02 V1.1 inputs and CFD-01 V1.0 handoff.

Run with Python -m hydro_disturb_bench.santos_inputs --input <zip-or-dir> --xlsx <file>.
No executable code or parameter expressions in either attachment are evaluated.
"""

import argparse
import csv
import hashlib
import io
import json
import math
import struct
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import numpy as np
from scipy.integrate import quad
from scipy.optimize import brentq
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

_STL_DTYPE = np.dtype([("normal", "<f4", 3), ("xyz", "<f4", (3, 3)), ("attribute", "<u2")])
_PARAMETERS = "01_CFD02_parameters.txt"
_PARAMETER_HASH = "11db46d4ab775b4fbcc0a9dacb4470c783757f7fe1a080149e5286037a73e54d"
_PROBES_X = [-30, -10, -3, 1, 2, 4]


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _components(edges):
    graph = coo_matrix((np.ones(len(edges)), tuple(edges.T)), shape=(edges.max() + 1,) * 2)
    return int(connected_components(graph, directed=False, return_labels=False))


def _face_vectors(tri):
    return np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]) / 2


def _volume(tri):
    # Flux of (0, 0, z) through the oriented surface. The z=0 cap contributes zero.
    return float(_face_vectors(tri)[:, 2] @ tri[:, :, 2].mean(axis=1))


def _seabed(tri, indices):
    """Integrate the exposed part exactly on a triangulated cutter straddling z=0."""
    z = tri[:, :, 2]
    _check(np.all(z != 0), "This cutter requires a transverse bed cut")
    count = (z > 0).sum(axis=1)
    wet = _volume(tri[count >= 2])
    crossing = (count == 1) | (count == 2)
    _check(crossing.any(), "No bed intersection")
    # Rotate each crossing facet so A is the only vertex on its side of the bed.
    single = count[crossing] == 1
    first = np.argmax((z[crossing] > 0) == single[:, None], axis=1)
    order = (first[:, None] + np.arange(3)) % 3
    rows = np.arange(len(order))[:, None]
    a, b, c = tri[crossing][rows, order].transpose(1, 0, 2)
    u = a + (b - a) * (a[:, 2] / (a[:, 2] - b[:, 2]))[:, None]
    v = a + (c - a) * (a[:, 2] / (a[:, 2] - c[:, 2]))[:, None]
    clipped = np.stack([a, u, v], axis=1)
    wet += _volume(clipped[single]) - _volume(clipped[~single])
    bed_area = float(np.cross(u, v)[:, 2] @ np.where(single, 1, -1) / 2)

    # Use crossing edge IDs, avoiding roundoff in interpolated contour endpoints.
    i, j, k = indices[crossing][rows, order].T
    endpoints = np.column_stack([i, j, i, k]).reshape(-1, 2)
    _, labels, degree = np.unique(
        np.sort(endpoints, axis=1), axis=0, return_inverse=True, return_counts=True
    )
    _check(
        np.all(degree == 2) and _components(labels.reshape(-1, 2)) == 1,
        "Broken or multiple bed loops",
    )
    _check(0 < wet < _volume(tri) and bed_area > 0, "Inverted or invalid bed cut")
    return {
        "exposed_volume_m3": wet,
        "contact_area_m2": bed_area,
        "contact_length_y_m": float(np.ptp(np.concatenate([u[:, 1], v[:, 1]]))),
        "bed_segments": len(order),
        "closed_bed_loops": 1,
    }


def audit_stl(data: bytes) -> tuple[dict, np.ndarray]:
    """Check indexed surface topology, orientation, file normals and bed intersection."""
    _check(len(data) >= 84, "Truncated STL")
    n = struct.unpack_from("<I", data, 80)[0]
    _check(n > 0 and len(data) == 84 + 50 * n, "Invalid STL triangle count")
    facets = np.frombuffer(data, _STL_DTYPE, offset=84)
    tri, normals = facets["xyz"].astype(float), facets["normal"].astype(float)
    _check(np.isfinite(tri).all() and np.isfinite(normals).all(), "Nonfinite STL")
    vectors = _face_vectors(tri)
    areas = np.linalg.norm(vectors, axis=1)
    _check(np.min(areas) > 0, "Degenerate triangle")
    error = np.linalg.norm(normals - vectors / areas[:, None], axis=1).max()
    _check(error < 1e-5, "File normal disagrees with triangle winding")
    vertices, indices = np.unique(tri.reshape(-1, 3), axis=0, return_inverse=True)
    indices = indices.reshape(-1, 3)
    a, b = indices.ravel(), np.roll(indices, -1, axis=1).ravel()
    edges, ids, counts = np.unique(
        np.sort(np.column_stack([a, b]), axis=1), axis=0, return_inverse=True, return_counts=True
    )
    _check(np.all(counts == 2), "Open or nonmanifold edges")
    _check(not np.any(np.bincount(ids.ravel(), weights=np.sign(a - b))), "Inconsistent winding")
    euler = len(vertices) - len(edges) + n
    _check(_components(edges) == 1 and euler == 2, "Unexpected cutter topology")
    volume = _volume(tri)
    _check(volume > 0, "Normals point inward")
    lo, hi = vertices.min(axis=0), vertices.max(axis=0)
    return {
        "vertices": len(vertices),
        "triangles": n,
        "edges": len(edges),
        "open_or_nonmanifold_edges": 0,
        "components": 1,
        "euler": euler,
        "max_unit_normal_error": float(error),
        "lower_m": lo.tolist(),
        "upper_m": hi.tolist(),
        "width_m": float(hi[0] - lo[0]),
        "length_m": float(hi[1] - lo[1]),
        "burial_fraction_of_width": float(-lo[2] / (hi[0] - lo[0])),
        "full_volume_m3": volume,
        **_seabed(tri, indices),
    }, vertices


def _gmm(centers: bytes, diameter: float, stl: dict, vertices: np.ndarray) -> dict:
    """Independent area integration using the exact axisymmetry about the y-axis."""
    rows = np.loadtxt(io.BytesIO(centers), delimiter=",", skiprows=1, ndmin=2)
    sigma = h = diameter / 4
    ys = np.arange(-4, 5) * diameter / 2
    expected = np.column_stack(
        [np.arange(1, 10), np.zeros(9), ys, np.full(9, h), np.full(9, sigma), np.ones(9)]
    )
    _check(
        rows.shape == expected.shape and np.allclose(rows, expected, atol=1e-12, rtol=0),
        "Wrong GMM centers, amplitudes or scales",
    )

    def radius_sq(y):
        axial = np.sum(np.exp(-0.5 * ((np.asarray(y)[..., None] - ys) / sigma) ** 2), axis=-1)
        return 2 * sigma**2 * (2 + np.log(axial))

    def integrate(fn, end):
        return 2 * quad(fn, 0, end, epsabs=1e-11, epsrel=1e-11)[0]

    tip = brentq(radius_sq, ys[-1], ys[-1] + diameter)
    toe = brentq(lambda y: radius_sq(y) - h * h, ys[-1], tip)
    full = integrate(lambda y: math.pi * radius_sq(y), tip)

    def buried(y):
        r2 = radius_sq(y)
        return r2 * math.acos(h / math.sqrt(r2)) - h * math.sqrt(r2 - h * h)

    wet = full - integrate(buried, toe)
    area = integrate(lambda y: 2 * math.sqrt(radius_sq(y) - h * h), toe)
    x, y, z = vertices.T
    radii = radius_sq(y)
    residual = np.abs(np.sqrt(x * x + (z - h) ** 2) - np.sqrt(np.maximum(0, radii))).max()
    # At rounded axial tips, radial distance is ill-conditioned. Test the implicit level as well.
    g_error = np.abs(
        np.exp(-2 + (radii - x * x - (z - h) ** 2) / (2 * sigma**2)) - math.exp(-2)
    ).max()
    _check(g_error < 1e-6, "STL vertices depart from GMM isosurface")
    exact = {
        "full_volume_m3": full,
        "exposed_volume_m3": wet,
        "contact_area_m2": area,
        "length_m": 2 * tip,
        "contact_length_y_m": 2 * toe,
        "width_m": 2 * math.sqrt(radius_sq(0)),
    }
    relative = {k: abs(stl[k] / v - 1) for k, v in exact.items()}
    _check(max(relative.values()) < 1e-3, "STL differs from GMM by >=0.1%")
    return {
        "analytic": exact,
        "stl_relative_errors": relative,
        "max_vertex_isovalue_error": float(g_error),
        "max_vertex_radial_error_m": float(residual),
    }


def _check_geometry_note(note, stl, gmm):
    expected = (
        f"Vertices {stl['vertices']} / triangles {stl['triangles']} / open edges 0 / Euler characteristic 2",
        f"Analytical volume {gmm['analytic']['full_volume_m3']:.9f} m^3",
        f"Triangulated volume {stl['full_volume_m3']:.9f} m^3",
        f"Relative volume difference {gmm['stl_relative_errors']['full_volume_m3']:.5%}",
    )
    _check(all(line in note.splitlines() for line in expected), "Geometry reference mismatch")
    for side in ("lower", "upper"):
        text = note.split(f"STL {side} bounds (m) [", 1)[1].split("]", 1)[0]
        xyz = [float(v) for v in text.split()]
        _check(
            len(xyz) == 3 and np.allclose(xyz, stl[f"{side}_m"], atol=5e-8, rtol=0),
            "Geometry bounds disagree",
        )


def _water(params, reference):
    """Recompute the supplied EOS-80 / Matthäus model without importing attachment code."""
    temp = params["Tref"] - 273.15
    s = params["SP"]
    sin2 = math.sin(math.radians(-25)) ** 2
    g = 9.780318 * (1 + sin2 * (5.2788e-3 + 2.36e-5 * sin2))
    depth_coeff = [-1.82e-15, 2.279e-10, -2.2512e-5, 9.72659, 0]
    dbar = brentq(
        lambda q: np.polyval(depth_coeff, q) / (g + 1.092e-6 * q) - params["depth"], 0, 10000
    )
    pabs = 101325 + dbar * 1e4
    bar = dbar / 10
    t = 1.00024 * temp

    def poly(*coefficients):
        return np.polyval(coefficients, t)

    r0 = (
        poly(6.536332e-9, -1.120083e-6, 1.001685e-4, -9.09529e-3, 0.06793952, 999.842594)
        + s * poly(5.3875e-9, -8.2467e-7, 7.6438e-5, -0.0040899, 0.824493)
        + s**1.5 * poly(-1.6546e-6, 0.00010227, -0.00572466)
        + 0.00048314 * s * s
    )
    k0 = (
        poly(-5.155288e-5, 0.01360477, -2.327105, 148.4206, 19652.21)
        + s * poly(-6.167e-5, 0.0109987, -0.603459, 54.6746)
        + s**1.5 * poly(-0.00053009, 0.016483, 0.07944)
    )
    k1 = (
        poly(-5.77905e-7, 0.000116092, 0.00143713, 3.239908)
        + s * poly(-1.6078e-6, -1.0981e-5, 0.0022838)
        + 0.000191075 * s**1.5
    )
    k2 = poly(5.2787e-8, -6.12293e-6, 8.50935e-5) + s * poly(9.1697e-10, 2.0816e-8, -9.9348e-7)
    rho = r0 / (1 - bar / (k0 + bar * (k1 + bar * k2)))
    pressure = pabs / 98066.5
    mu = 1e-3 * (
        np.polyval([-1.6826e-5, 0.0014467, -0.061299, 1.7900], temp)
        + s * np.polyval([7.5986e-8, -4.7172e-6, 4.8429e-5, 0.0024727], temp)
        + pressure * np.polyval([-2.5853e-7, 1.355e-5, -1.7913e-4], temp)
        + pressure**2 * np.polyval([1.1652e-10, -6.0833e-9, 9.5182e-8], temp)
    )
    re = rho * params["U"] * params["B"] / mu
    checks = {
        line.split()[0]: list(map(float, line.split()[1:])) for line in reference.splitlines()
    }
    for key, expected in {
        "depth_m,latitude_deg,T_C,SP": [params["depth"], -25, temp, s],
        "sea_dbar,absolute_MPa": [dbar, pabs / 1e6],
        "rho_kg_m3,mu_Pa_s,nu_m2_s": [rho, mu, mu / rho],
        "Re_U1_B0.72812257": [re],
    }.items():
        _check(
            len(checks[key]) == len(expected)
            and np.allclose(checks[key], expected, rtol=1e-9, atol=0),
            f"Water reference mismatch at {key}",
        )
    _check(
        round(rho) == params["rho"]
        and round(mu, 6) == params["mu"]
        and round(pabs / 1e6, 4) == params["Pabs"],
        "Incorrect engineering rounding",
    )
    nu = params["mu"] / params["rho"]
    return {
        "reference": {
            "sea_dbar": dbar,
            "absolute_MPa": pabs / 1e6,
            "rho_kg_m3": rho,
            "mu_Pa_s": mu,
            "nu_m2_s": mu / rho,
            "Re_B": re,
        },
        "model": {
            "rho_kg_m3": params["rho"],
            "mu_Pa_s": params["mu"],
            "nu_m2_s": nu,
            "Re_B": params["U"] * params["B"] / nu,
            "outlet_gauge_Pa": params["pout"],
        },
    }


def _sampling(params, probes, stl):
    points = list(csv.DictReader(io.StringIO(probes)))
    _check(len(points) == 6, "Six probes required")
    lower = np.array([params[f"r{ax}"] for ax in "xyz"])
    upper = lower + params["Nroi"] * np.array([params[f"d{ax}"] for ax in "xyz"])
    domain = np.array([params[f"L{ax}"] for ax in "xyz"])
    origin = np.array([-domain[0] / 2, -domain[1] / 2, params["z0"]])
    _check(np.all(origin <= lower) and np.all(origin + domain >= upper), "ROI outside fluid box")
    for n, (row, x) in enumerate(zip(points, _PROBES_X, strict=True)):
        point = np.array([float(row[f"{ax}_m"]) for ax in "xyz"])
        _check(
            row["id"] == f"P{n + 1}"
            and row["region"] == ("upstream" if n < 3 else "wake")
            and np.array_equal(point, [x, 0, 0.5]),
            "Unexpected probe position or ID",
        )
        _check(
            np.all(point > origin)
            and np.all(point < origin + domain)
            and abs(x) > stl["width_m"] / 2,
            "Probe outside water",
        )
        _check(
            bool(np.all((point >= lower) & (point <= upper))) == (n >= 3),
            "Probe ROI classification",
        )
    duration, dt = params["keep"], params["dt"]
    frames = round(duration / dt) + 1
    _check(
        math.isclose((frames - 1) * dt, duration) and params["dtmax"] <= dt, "Nonintegral schedule"
    )
    time = {
        "warm_s": params["warm"],
        "stop_s": params["warm"] + duration,
        "dt_s": dt,
        "dt_max_s": params["dtmax"],
        "dt_check_s": params["dtmax"] / 2,
        "dt_star": dt * params["U"] / params["B"],
        "frames": frames,
        "pairs_at_1_3_5_s": [frames - round(lag / dt) for lag in (1, 3, 5)],
    }
    grids = {}
    for key, suffix in (("interface", ""), ("candidate", "2")):
        dims = [int(params[f"N{ax}2"] if suffix else params["Nroi"]) for ax in "xyz"]
        step = np.array([params[f"d{ax}{suffix}"] for ax in "xyz"])
        _check(np.allclose(lower + step * dims, upper, atol=1e-12, rtol=0), "ROI extents disagree")
        grids[key] = {
            "shape_TCZYX": [frames, 4, *dims[::-1]],
            "first_xyz_m": (lower + step / 2).round(9).tolist(),
            "last_xyz_m": (upper - step / 2).round(9).tolist(),
            "main_float32_GiB": frames * 16 * math.prod(dims) / 2**30,
        }
    return {
        "probes_x_m": _PROBES_X,
        "probes_yz_m": [0, 0.5],
        "outside_roi": ["P1", "P2", "P3"],
        "time": time,
        "grids": grids,
    }


def _workbook(data, params, stl, sampling):
    # This handoff is a single, known sheet. Compare values AND formula sources with our arithmetic.
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        shared = [
            "".join(t.text or "" for t in node.findall(".//{*}t"))
            for node in ET.fromstring(book.read("xl/sharedStrings.xml"))
        ]
        sheet = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
    cells, formulas = {}, {}
    for cell in sheet.findall(".//{*}c"):
        address = cell.get("r")
        value = cell.findtext("{*}v")
        if value is not None:
            cells[address] = shared[int(value)] if cell.get("t") == "s" else value
        if cell.find("{*}f") is not None:
            formulas[address] = cell.findtext("{*}f")
    expected = {
        "C3": "CFD-01",
        "C7": "部分埋入式横向管缆",
        "E7": "70 × 30 × 18",
        "G7": "沿 +X，管缆沿 Y",
        "C8": f"{stl['length_m']:.3f} / {stl['width_m']:.3f} / {stl['upper_m'][2]:.3f}",
        "E8": round(-stl["lower_m"][2], 4),
        "G8": "1 × 9 × 1",
        "C9": params["D"],
        "E9": params["D"] / 2,
        "G9": params["D"] / 4,
        "C10": params["depth"],
        "E10": params["Tref"] - 273.15,
        "G10": params["SP"],
        "C11": params["rho"],
        "E11": params["mu"],
        "G11": params["pout"],
        "C12": params["U"],
        "E12": params["I"],
        "G12": params["lt"],
        "C13": "URANS SST k-ω",
        "E13": params["dtmax"],
        "G13": "床面与管缆无滑移",
        "C17": params["warm"],
        "E17": params["keep"],
        "G17": params["dt"],
        "C18": 1 / params["dt"],
        "E18": sampling["time"]["frames"],
        "G18": "上游 3 个，下游 3 个",
        "C19": "−1.2 至 5.2",
        "E19": "−3.2 至 3.2",
        "G19": "0 至 3.2",
        "C20": "u、v、w、p",
        "E20": 4,
        "G20": 4,
        "C21": "T, C, Z, Y, X",
        "E21": "k、ω、流体掩码",
        "G21": "x、y、z、t",
        "C22": "−30, −10, −3, 1, 2, 4",
        "E22": "0 / 0.5",
    }
    for address, expected_value in expected.items():
        actual = cells.get(address)
        matches = (
            actual == expected_value
            if isinstance(expected_value, str)
            else (actual is not None and math.isclose(float(actual), expected_value, rel_tol=1e-12))
        )
        _check(matches, f"Handoff mismatch at {address}")
    _check(
        formulas
        == {
            "C18": 'IF(G17>0,1/G17,"待填")',
            "E18": 'IF(OR(G17<=0,E17<=0),"待填",INT(ROUND(E17/G17,9))+1)',
        },
        "Unexpected workbook formulas",
    )
    return {
        "label_C3": cells["C3"],
        "values_checked": len(expected),
        "formulas_checked": sorted(formulas),
    }


def audit(source: Path, xlsx: Path) -> dict:
    if source.is_dir():
        files = {
            p.name: p.read_bytes() for p in source.iterdir() if p.is_file() and p.name[:2].isdigit()
        }
        digest = {}
    else:
        data = source.read_bytes()
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            _check(len(set(archive.namelist())) == len(archive.namelist()), "Duplicate ZIP entries")
            files = {name: archive.read(name) for name in archive.namelist()}
        digest = {"zip": _sha(data)}
    book = xlsx.read_bytes()
    digest.update({"xlsx": _sha(book), **{name: _sha(files[name]) for name in sorted(files)}})
    # Reject edits to this frozen SI parameter set, including units and all derived expressions.
    _check(digest[_PARAMETERS] == _PARAMETER_HASH, "Different V1.1 COMSOL parameter file")
    params = {}
    for line in files[_PARAMETERS].decode().splitlines():
        key, expr, _ = line.split("\t")
        if not ("bg_" in expr or expr.startswith("exp")):
            params[key.removeprefix("bg_")] = float(expr.partition("[")[0])
    stl, vertices = audit_stl(files["03_CFD02_GMM_V1_m.stl"])
    gmm = _gmm(files["02_centers_m.csv"], params["D"], stl, vertices)
    _check_geometry_note(files["04_geometry_check.txt"].decode(), stl, gmm)
    _check(abs(stl["width_m"] - params["B"]) < 1e-6, "Incorrect Re width")
    sampling = _sampling(params, files["05_probe_points.csv"].decode("utf-8-sig"), stl)
    return {
        "status": "INPUTS_ONLY_PASS",
        "case": "CFD-02 V1.1",
        "sha256": digest,
        "handoff": _workbook(book, params, stl, sampling),
        "water": _water(params, files["08_water_check.txt"].decode()),
        "stl": stl,
        "gmm": gmm,
        "expected_fluid_volume_m3": params["Lx"] * params["Ly"] * params["Lz"]
        - stl["exposed_volume_m3"],
        "sampling": sampling,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--xlsx", type=Path, required=True)
    parser.add_argument("--out", type=Path, help="New JSON file. Defaults to stdout.")
    args = parser.parse_args()
    try:
        report = audit(args.input, args.xlsx)
    except (OSError, ValueError, KeyError, IndexError, zipfile.BadZipFile, ET.ParseError) as error:
        parser.exit(1, f"CFD-02 input audit failed: {error}\n")
    result = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x", encoding="utf-8", newline="\n") as file:
            file.write(result + "\n")
    else:
        print(result)


if __name__ == "__main__":
    main()
