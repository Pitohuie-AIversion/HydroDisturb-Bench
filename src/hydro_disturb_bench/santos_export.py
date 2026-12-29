"""CFD-02 native solution -> SI HDF5. No cylinder axis mapping or extrapolation.

Use one grid at a time on the *same* saved solutions, in chronological order.
The inclusive defaults select 30..90 s. For a pilot pass --start and --stop
explicitly. --offsets adds a time origin (seconds) per local-clock checkpoint.

    python santos_export.py part1.mph part2.mph --dataset dset2 --grid 64 --output roi.h5

The caller owns COMSOL. The export API expects a dedicated MPh client with
no input models already open. read_probes() operates on a live Java Model.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import numpy as np

PROBE_XYZ = np.array([(x, 0.0, 0.5) for x in (-30, -10, -3, 1, 2, 4)])
DT = 0.05
TIME_TOL = 1e-8


def axes(grid: int):
    """Physical cell centers in x, y, z order."""
    if grid not in (64, 128):
        raise ValueError("grid must be 64 or 128")
    return tuple(
        low + (np.arange(n) + 0.5) * (length / n)
        for low, length, n in ((-1.2, 6.4, grid), (-3.2, 6.4, grid), (0.0, 3.2, 64))
    )


@contextmanager
def _interp(java, dataset, omega):
    """COMSOL Interp.getData() has dimensions [expression, solnum, point]."""
    from jpype import JArray, JDouble, JInt, JString

    if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", omega):
        raise ValueError("omega must name an SST field")
    ds = java.result().dataset(dataset)
    if str(ds.getType()) != "Solution":
        raise ValueError(f"{dataset} must be a native Solution dataset")
    solution = java.sol(str(ds.getString("solution")))
    times = np.array(solution.getPVals(), dtype=float)
    if (
        times.ndim != 1
        or not len(times)
        or not np.isfinite(times).all()
        or (np.diff(times) <= 0).any()
    ):
        raise ValueError(f"{dataset} has no ordered transient values")
    tag = "santos" + uuid4().hex[:12]
    nodes = java.result().numerical()
    node = nodes.create(tag, "Interp")
    try:
        node.set("data", dataset)
        node.set("ext", 0.0)
        node.set("coorderr", "off")
        # COMSOL SST dependent variables are u, v, w, p, k and om. dom is
        # evaluated separately from these fields to identify the meshed water.
        node.set("expr", JArray(JString)(["u", "v", "w", "p", "k", omega, "dom", "t"]))

        def evaluate(xyz, solnums):
            node.set("solnum", JArray(JInt)(solnums))
            node.setInterpolationCoordinates(JArray(JDouble, 2)(np.ascontiguousarray(xyz)))
            node.run()
            result = np.asarray(node.getData(), dtype=float)
            if result.shape != (8, len(solnums), xyz.shape[1]):
                raise ValueError(f"Unexpected Interp dimensions {result.shape}")
            return result

        yield times, evaluate
    finally:
        nodes.remove(tag)


def read_probes(java, dataset, omega="om"):
    """Return native seconds [T] and [T,P1..P6,(u,v,w,p,k,omega)] in SI."""
    with _interp(java, dataset, omega) as (times, evaluate):
        values = evaluate(PROBE_XYZ.T, list(range(1, len(times) + 1)))
        if not np.isfinite(values).all() or (values[6] <= 0).any():
            raise ValueError("Missing full-domain probe or nonfinite probe value")
        if not np.allclose(values[7], times[:, None], rtol=0, atol=TIME_TOL):
            raise ValueError("Probe time differs from native saved time")
        return times, values[:6].transpose(1, 2, 0).copy()


def _check_mask(xyz, fluid):
    # Guard against holes, unit errors or inverted polarity. The nominal GMM
    # effective radius is a sanity check only, never the mask used for sampling.
    x, y, z = xyz
    axial = sum(np.exp(-0.5 * ((y - i * 0.344) / 0.172) ** 2) for i in range(-4, 5))
    distance2 = x**2 + (z - 0.172) ** 2 - 2 * 0.172**2 * np.log(axial)
    if np.any(fluid & (distance2 < 0.324**2)) or np.any(~fluid & (distance2 > 0.364**2)):
        raise ValueError("Native domain mask disagrees with GMM beyond 0.02 m effective radius")


def _slab(data, time):
    domain = data[6]
    if np.isinf(domain).any() or np.any(domain < 0):
        raise ValueError("Invalid domain index")
    fluid = domain > 0
    if not np.isfinite(data[:, fluid]).all():
        raise ValueError("Nonfinite field in meshed water")
    if not np.allclose(data[7, fluid], time, atol=TIME_TOL, rtol=0):
        raise ValueError("Sampled time differs from native saved time")
    if not np.isnan(data[:6, ~fluid]).all():
        raise ValueError("Nonempty field outside the water domain")
    with np.errstate(over="raise"):
        return fluid, np.where(fluid, data[:6], 0).astype(np.float32)


def _digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as src:
        for data in iter(lambda: src.read(4 << 20), b""):
            digest.update(data)
    return digest.hexdigest()


def _conditions(java):
    """Read the source model, never infer the physical conditions from its name."""
    names = (
        "bg_rho",
        "bg_mu",
        "bg_B",
        "bg_U",
        "bg_Re",
        "bg_depth",
        "bg_pout",
        "bg_I",
        "bg_lt",
        "bg_dt",
        "bg_ux",
        "bg_uy",
        "bg_uz",
    )
    params = java.param()
    measured = {name: float(params.evaluate(name)) for name in names}
    expected = (
        1037,
        0.001647,
        0.72812257,
        1,
        1037 * 0.72812257 / 0.001647,
        2000,
        0,
        0.05,
        0.0344,
        DT,
        1,
        0,
        0,
    )
    for name, value in zip(names, expected):
        if not np.isclose(measured[name], value, rtol=1e-8, atol=1e-12):
            raise ValueError(f"Mismatch in CFD-02 condition {name}={measured[name]}")
    return measured


@contextmanager
def _load(client, path):
    digest = _digest(path)
    try:
        model = client.load(str(path))
        try:
            yield model.java, digest
        finally:
            client.remove(model)
    finally:
        if _digest(path) != digest:
            raise ValueError(f"Input model changed during export: {path}")


def _init_h5(h5, coords, count, dataset, omega):
    x, y, z = coords
    shape = (len(z), len(y), len(x))
    h5.attrs.update(
        case_id="CFD-02",
        native_dataset=dataset,
        omega_expression=omega,
        pressure="gauge relative to outlet",
        sampling="cell_centered",
        interpolation="COMSOL Interp ext=0",
        dt_s=DT,
    )
    for key, axis in zip("xyz", coords):
        h5.create_dataset(key, data=axis).attrs["units"] = "m"
    h5.create_dataset("t", shape=(count,), dtype="f8").attrs["units"] = "s"
    h5.create_dataset("probe_xyz", data=PROBE_XYZ).attrs["units"] = "m"
    h5.create_dataset("probes", (count, 6, 6), dtype="f8").attrs.update(
        axes="T,probe,channel",
        ids="P1,P2,P3,P4,P5,P6",
        channels="u,v,w,p,k,omega",
        units="m/s,m/s,m/s,Pa,m^2/s^2,1/s",
    )
    h5.create_dataset("fluid_mask", shape, dtype="u1").attrs.update(
        axes="Z,Y,X",
        meaning="1=water,0=solid",
        solid_fill=0,
    )
    chunk_z = 65536 // (len(x) * len(y))
    for key, channels, units in (
        ("flow", (4,), "m/s,m/s,m/s,Pa"),
        ("k", (), "m^2/s^2"),
        ("omega", (), "1/s"),
    ):
        field = h5.create_dataset(
            key,
            (count, *channels, *shape),
            dtype="f4",
            chunks=(1, *channels, chunk_z, len(y), len(x)),
            compression="gzip",
            compression_opts=4,
            shuffle=True,
            fletcher32=True,
        )
        field.attrs.update(axes="T,C,Z,Y,X" if channels else "T,Z,Y,X", units=units)
    h5["flow"].attrs["channels"] = "u,v,w,p"
    return chunk_z


def _write_frame(h5, coords, chunk_z, frame, evaluate, solnum, time):
    x, y, z = coords
    for first in range(0, len(z), chunk_z):
        rows = slice(first, first + chunk_z)
        zz, yy, xx = np.meshgrid(z[rows], y, x, indexing="ij")
        xyz = np.stack([a.ravel() for a in (xx, yy, zz)])
        data = evaluate(xyz, [solnum])[:, 0, :]
        fluid, values = _slab(data, time)
        if frame == 0:
            _check_mask(xyz, fluid)
            h5["fluid_mask"][rows] = fluid.reshape(zz.shape)
        elif not np.array_equal(h5["fluid_mask"][rows].ravel(), fluid):
            raise ValueError("Static fluid mask changed between native solutions")
        fields = values.reshape(6, *zz.shape)
        h5["flow"][frame, :, rows] = fields[:4]
        h5["k"][frame, rows] = fields[4]
        h5["omega"][frame, rows] = fields[5]


def export(
    client,
    models,
    output,
    *,
    dataset="dset2",
    grid=64,
    start=30.0,
    stop=90.0,
    offsets=None,
    omega="om",
):
    """Stream exactly the requested native samples. Never replace an existing file."""
    import h5py

    paths = [Path(p).resolve(strict=True) for p in models]
    offsets = [0.0] * len(paths) if offsets is None else list(offsets)
    if not paths or len(offsets) != len(paths) or not np.isfinite(offsets).all():
        raise ValueError("Need one finite offset per model")
    count = round((stop - start) / DT) + 1
    if count < 1 or abs(start + (count - 1) * DT - stop) > TIME_TOL:
        raise ValueError("Inclusive time window must be aligned to 0.05 s")
    coords = axes(grid)
    target = Path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    required = count * 6 * grid**2 * 64 * 4
    if shutil.disk_usage(target.parent).free < required + (64 << 20):
        raise OSError("Insufficient disk space for uncompressed flow and auxiliary fields")
    partial = target.with_name(target.name + ".partial")
    frame = 0
    sources = []
    with h5py.File(partial, "x") as h5:
        chunk_z = _init_h5(h5, coords, count, dataset, omega)
        for path, offset in zip(paths, offsets):
            with _load(client, path) as (java, digest):
                conditions = _conditions(java)
                if not sources:
                    h5.attrs.update(conditions)
                    h5.create_dataset(
                        "condition",
                        data=[
                            np.log10(conditions["bg_Re"]),
                            conditions["bg_U"],
                            conditions["bg_B"],
                        ],
                    ).attrs.update(channels="log10(Re_B),U0,B", units="1,m/s,m")
                local, probes = read_probes(java, dataset, omega)
                absolute = local + offset
                first_frame = frame
                with _interp(java, dataset, omega) as (_, evaluate):
                    for i, time in enumerate(absolute):
                        if time < start - TIME_TOL or time > stop + TIME_TOL:
                            continue
                        if i == 0 and frame and abs(time - h5["t"][frame - 1]) <= TIME_TOL:
                            if not np.allclose(
                                h5["probes"][frame - 1], probes[i], rtol=1e-6, atol=1e-8
                            ):
                                raise ValueError("Discontinuous checkpoint probes at shared time")
                            continue
                        if frame >= count or abs(time - (start + frame * DT)) > TIME_TOL:
                            raise ValueError(
                                f"Missing, overlapping or off-grid frame at {time:g} s"
                            )
                        _write_frame(h5, coords, chunk_z, frame, evaluate, i + 1, local[i])
                        h5["probes"][frame] = probes[i]
                        h5["t"][frame] = time
                        frame += 1
                sources.append(
                    dict(
                        file=path.name,
                        sha256=digest,
                        offset_s=float(offset),
                        first_frame=first_frame,
                        count=frame - first_frame,
                    )
                )
        if frame != count:
            raise ValueError(f"Expected {count} frames, received {frame}")
        h5.attrs["sources"] = json.dumps(sources)
    # Atomic no-replace publication on the same volume. Keep the partial file
    # for investigation on failure. Never present a failed run as complete.
    if os.name == "nt":
        partial.rename(target)
    else:
        os.link(partial, target)
        partial.unlink()
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", nargs="+", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--dataset", default="dset2")
    parser.add_argument("--grid", type=int, choices=(64, 128), default=64)
    parser.add_argument("--start", type=float, default=30.0)
    parser.add_argument("--stop", type=float, default=90.0)
    parser.add_argument("--offsets", type=float, nargs="+")
    parser.add_argument("--omega", default="om")
    parser.add_argument("--cores", type=int, default=1)
    args = vars(parser.parse_args())
    if __package__:
        from .santos_case import start_client
    else:
        from santos_case import start_client

    client = start_client(args.pop("cores"))
    print(export(client, **args))


if __name__ == "__main__":
    main()
