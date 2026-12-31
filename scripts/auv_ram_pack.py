"""Offline packer for finished HydroDisturb MCP mmap exports. No solver calls."""

import argparse
import hashlib
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import h5py
import numpy as np
import psutil
from scipy.sparse import csr_matrix, load_npz, save_npz

GIB = 1 << 30


def solver_present():
    for p in psutil.process_iter():
        name = ""
        try:
            name = p.name().lower()
            if "comsol" in name:
                return True
            if name in ("java.exe", "javaw.exe", "java"):
                if "comsol" in " ".join(p.cmdline()).lower():
                    return True
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            if name in ("java.exe", "javaw.exe", "java"):
                return True
    return False


def budget(mem, rss, limit):
    # Reserve 10% or 24 GiB on the 224 GiB guest, plus allocation headroom.
    reserve = min(mem.total // 3, max(24 * GIB, mem.total // 10))
    return max(0, min(limit - rss, (mem.available - reserve) * 3 // 4))


def available():
    if solver_present():
        return 0
    room = budget(psutil.virtual_memory(), psutil.Process().memory_info().rss, 128 * GIB)
    if os.name == "nt":
        import ctypes

        # MEMORYSTATUSEX. ullAvailPageFile bounds new private commits.
        status = (ctypes.c_uint64 * 8)()
        status[0] = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise ctypes.WinError()
        room = min(room, max(0, status[4] - min(16 * GIB, status[3] // 8)))
    return room


def wait_idle(need):
    while available() < need:
        print("Paused: solver active or insufficient memory", flush=True)
        time.sleep(30)


def read(root, key):
    return np.load(root / (key + ".npy"), mmap_mode="r", allow_pickle=False)


def interpolation(nodes, roi, cache):
    """Use exported element connectivity. Never bridge holes with Delaunay."""
    xyz, tet, prism = [read(nodes, k) for k in ("coords", "cells_tet", "cells_prism")]
    axes = [read(roi, k) for k in "xyz"]
    mask = read(roi, "fluid_mask")
    if mask.shape != tuple(map(len, axes)) or not np.isin(mask, [0, 1]).all():
        raise ValueError("invalid fluid mask")
    digest = hashlib.sha256(b"vtk-linear-v1")
    for a in (xyz, tet, prism, *axes, mask):
        digest.update(str((a.shape, a.dtype)).encode())
        digest.update(np.ascontiguousarray(a).tobytes())
    path = cache / (digest.hexdigest() + ".npz")
    if path.exists():
        return load_npz(path)
    from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
    from vtkmodules.vtkCommonCore import reference, vtkPoints
    from vtkmodules.vtkCommonDataModel import (
        vtkCellArray,
        vtkGenericCell,
        vtkStaticCellLocator,
        vtkUnstructuredGrid,
    )

    points = vtkPoints()
    points.SetData(numpy_to_vtk(np.ascontiguousarray(xyz, dtype=float), deep=True))
    mesh = vtkUnstructuredGrid()
    mesh.SetPoints(points)
    for cells, n in ((tet, 4), (prism, 6)):
        if cells.size and (
            cells.shape[1:] != (n,)
            or cells.dtype.kind not in "iu"
            or cells.min() < 0
            or cells.max() >= len(xyz)
        ):
            raise ValueError("invalid connectivity")
    types = np.repeat(np.array([10, 13], np.uint8), [len(tet), len(prism)])
    offsets = np.cumsum(np.r_[0, np.where(types == 10, 4, 6)], dtype=np.int64)
    ids = np.concatenate([tet.ravel(), prism.ravel()]).astype(np.int64)
    cells = vtkCellArray()
    cells.SetData(numpy_to_vtkIdTypeArray(offsets), numpy_to_vtkIdTypeArray(ids))
    mesh.SetCells(numpy_to_vtk(types), cells)
    locator = vtkStaticCellLocator()
    locator.SetDataSet(mesh)
    locator.BuildLocator()
    cell = vtkGenericCell()
    sub = reference(0)
    pc, w = [0.0] * 3, [0.0] * 6
    indices = np.zeros((mask.size, 6), np.int32)
    weights = np.zeros((mask.size, 6))
    targets = np.column_stack([a[i] for a, i in zip(axes, np.nonzero(mask))])
    for j, (row, point) in enumerate(zip(np.flatnonzero(mask), targets)):
        if j % 32768 == 0:
            wait_idle(128 << 20)
        k = locator.FindCell(point, 0.0, cell, sub, pc, w)
        if k < 0:
            raise ValueError(f"Fluid voxel {point} outside original mesh")
        verts = ids[offsets[k] : offsets[k + 1]]
        indices[row, : len(verts)] = verts
        weights[row, : len(verts)] = w[: len(verts)]
    mat = csr_matrix(
        (weights.ravel(), indices.ravel(), np.arange(0, 6 * mask.size + 1, 6)),
        shape=(mask.size, len(xyz)),
    )
    mat.eliminate_zeros()
    if not np.allclose(mat.sum(axis=1).A1, mask.ravel()) or not np.allclose(
        (mat @ xyz)[mask.ravel() != 0], targets, atol=2e-6, rtol=1e-6
    ):
        raise ValueError("Interpolation coordinate check failed")
    tmp = cache / (uuid.uuid4().hex + ".npz")
    save_npz(tmp, mat, compressed=False)
    os.replace(tmp, path)
    return mat


def pack(nodes, output, roi=None, workers=4):
    if not 1 <= workers <= 8:
        raise ValueError("workers must be 1..8")
    wait_idle(2 * GIB)
    data = read(nodes, "fields")
    times = read(nodes, "times")
    if (
        data.ndim != 3
        or not data.flags.c_contiguous
        or data.dtype not in (np.float32, np.float64)
        or times.shape != (len(data),)
        or not len(times)
        or not np.isfinite(times).all()
        or not (np.diff(times) > 0).all()
        or len(read(nodes, "coords")) != data.shape[1]
    ):
        raise ValueError("Invalid node data or time axis")
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(output)
    mat = None
    shape = data.shape
    if roi:
        cache = output.parent / "weights"
        cache.mkdir(exist_ok=True)
        mat = interpolation(nodes, roi, cache)
        shape = (len(data), data.shape[-1], *read(roi, "fluid_mask").shape)
    size = int(np.prod(shape[1:])) * data.itemsize
    scratch = (workers + 3) * (size * 4 + data[0].nbytes)
    if psutil.disk_usage(str(output.parent)).free < size * len(data) + 2 * GIB:
        raise OSError("Insufficient output space")
    partial = output.with_name(output.name + ".partial")
    hashes = []

    def transform(frame):
        if not np.isfinite(frame).all():
            raise ValueError("Nonfinite input")
        if mat is None:
            return frame
        grid = np.ascontiguousarray((mat @ frame).T.reshape(shape[1:]), dtype=data.dtype)
        if not np.isfinite(grid).all():
            raise ValueError("Nonfinite grid")
        return grid

    with (
        h5py.File(partial, "x") as h,
        ThreadPoolExecutor(workers) as pool,
        (nodes / "fields.npy").open("rb") as raw,
    ):
        for key in ("times", "dt", "clean_window_mask"):
            h[key] = read(nodes, key)
        keys = (
            ("x", "y", "z", "fluid_mask", "wall_distance")
            if roi
            else (
                "coords",
                "cells_tet",
                "cells_prism",
                "node_mask",
                "wall_distance",
                "pipe_surface_tri",
            )
        )
        for key in keys:
            h[key] = read(roi or nodes, key)
        for src, attr in ((nodes, "node_metadata"), (roi, "roi_metadata")):
            if src and (src / "metadata.json").exists():
                h.attrs[attr] = (src / "metadata.json").read_text(encoding="utf-8")
        fields = h.create_dataset("fields", shape, dtype=data.dtype, chunks=(1, *shape[1:]))
        pos = 0
        while pos < len(data):
            wait_idle(scratch + workers * size)
            # Stage outputs incrementally so pressure can flush the queue early.
            cap = max(1, (available() - scratch) // size)
            batch = []
            for i in range(pos, min(pos + cap, len(data)), workers):
                if available() < scratch + workers * size:
                    break
                n = min(workers, pos + cap - i, len(data) - i)
                raw.seek(data.offset + i * data[0].nbytes)
                frames = np.fromfile(raw, dtype=data.dtype, count=n * data[0].size)
                batch.extend(pool.map(transform, frames.reshape(n, *data.shape[1:])))
                del frames
            if not batch:
                continue
            if solver_present():
                batch.clear()
                continue
            for j in range(len(batch)):
                if j % 8 == 0 and solver_present():
                    break
                fields[pos] = batch[j]
                hashes.append(hashlib.sha256(batch[j]).digest())
                batch[j] = None
                pos += 1
            batch.clear()
            h.flush()
            print(f"Written {pos}/{len(data)}", flush=True)
    with h5py.File(partial, "r") as h:
        for key in h:
            if key != "fields":
                wait_idle(128 << 20)
                src = nodes if key in ("times", "dt", "clean_window_mask") else roi or nodes
                if not np.array_equal(h[key][:], read(src, key)):
                    raise ValueError(f"Static mismatch: {key}")
        for i, checksum in enumerate(hashes):
            if i % 8 == 0:
                wait_idle(size * 2)
            if hashlib.sha256(h["fields"][i]).digest() != checksum:
                raise ValueError(f"Readback failed at frame {i}")
    if output.exists():
        raise FileExistsError(output)
    partial.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("nodes", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--roi", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    if os.name == "nt":
        psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    pack(**vars(args))
