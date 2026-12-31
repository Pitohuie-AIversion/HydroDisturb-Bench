import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

h5py = pytest.importorskip("h5py")
pytest.importorskip("psutil")
pytest.importorskip("vtkmodules")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import auv_ram_pack as pack


def test_pressure(monkeypatch):
    gib = pack.GIB
    mem = SimpleNamespace(total=224 * gib, available=194 * gib)
    assert pack.budget(mem, 0, 128 * gib) == 127.5 * gib
    mem.available = 22 * gib
    assert pack.budget(mem, 0, 128 * gib) == 0
    monkeypatch.setattr(pack, "solver_present", lambda: True)
    assert pack.available() == 0


def test_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(pack, "solver_present", lambda: False)
    monkeypatch.setattr(pack, "available", lambda: 4 * pack.GIB)
    xyz = np.array(
        [
            [0, 0, 0],
            [1, 0, 0],
            [0, 1, 0],
            [0, 0, 1],
            [2, 0, 0],
            [3, 0, 0],
            [2, 1, 0],
            [2, 0, 1],
            [3, 0, 1],
            [2, 1, 1],
        ],
        float,
    )
    fields = np.array([xyz + j for j in range(5)], np.float32)
    for k, v in dict(
        coords=xyz,
        cells_tet=[[0, 1, 2, 3]],
        cells_prism=[[4, 5, 6, 7, 8, 9]],
        pipe_surface_tri=[[0, 1, 2]],
        times=np.arange(5.0),
        dt=np.ones(5),
        clean_window_mask=np.ones(5),
        wall_distance=np.ones(10),
        node_mask=np.ones(10),
        fields=fields,
    ).items():
        np.save(tmp_path / k, v)
    roi = tmp_path / "roi"
    roi.mkdir()
    for k, v in dict(
        x=[0.125, 1.5, 2.125],
        y=[0.25],
        z=[0.25],
        fluid_mask=[[[1]], [[0]], [[1]]],
        wall_distance=np.ones((3, 1, 1)),
    ).items():
        np.save(roi / k, v)
    # Solver appears between staging and writing. Retry without skipping frames.
    checks = iter([True, False])
    monkeypatch.setattr(pack, "solver_present", lambda: next(checks, False))
    pack.pack(tmp_path, tmp_path / "nodes.h5")
    with h5py.File(tmp_path / "nodes.h5") as f:
        np.testing.assert_array_equal(f["fields"][:], fields)
    for i in range(2):
        path = tmp_path / f"grid{i}.h5"
        pack.pack(tmp_path, path, roi)
        with h5py.File(path) as f:
            assert f["fields"].chunks == (1, 3, 3, 1, 1)
            for t in range(5):
                expected = np.array([[0.125, 0.25, 0.25], [2.125, 0.25, 0.25]]) + t
                np.testing.assert_allclose(f["fields"][t][:, [0, 2], 0, 0].T, expected)
                assert not f["fields"][t, :, 1].any()
    assert len(list((tmp_path / "weights").glob("*.npz"))) == 1
    with pytest.raises(FileExistsError):
        pack.pack(tmp_path, path, roi)
    np.save(roi / "fluid_mask", np.ones((3, 1, 1)))
    with pytest.raises(ValueError, match="outside original"):
        pack.pack(tmp_path, tmp_path / "bad.h5", roi)
