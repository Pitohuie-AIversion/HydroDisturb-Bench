"""Synthetic COMSOL API fixtures only. No solver or baseline files needed."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from hydro_disturb_bench import santos_export as export

PARAMS = dict(
    bg_rho=1037,
    bg_mu=0.001647,
    bg_B=0.72812257,
    bg_U=1,
    bg_Re=1037 * 0.72812257 / 0.001647,
    bg_depth=2000,
    bg_pout=0,
    bg_I=0.05,
    bg_lt=0.0344,
    bg_dt=0.05,
    bg_ux=1,
    bg_uy=0,
    bg_uz=0,
)


class _Node:
    """Position-dependent values catch swapped axes or misordered solutions."""

    def __init__(self, times, offset):
        self.times = np.array(times)
        self.offset = offset
        self.props = {}

    def set(self, key, value):
        self.props[key] = value

    def setInterpolationCoordinates(self, coords):
        self.props["coord"] = coords
        self.ready = False

    def run(self):
        self.ready = True

    def getData(self):
        assert self.ready
        assert self.props["ext"] == 0
        assert self.props["coorderr"] == "off"
        assert self.props["expr"] == ["u", "v", "w", "p", "k", "om", "dom", "t"]
        x, y, z = self.props["coord"]
        g = sum(
            np.exp(-(x**2 + (y - i * 0.344) ** 2 + (z - 0.172) ** 2) / (2 * 0.172**2))
            for i in range(-4, 5)
        )
        result = []
        for index in self.props["solnum"]:
            t = self.times[index - 1]
            full = np.ones_like(x)
            data = np.array([x, y, z, (t + self.offset) * full, 2 * full, 3 * full, full, t * full])
            data[:, g >= np.exp(-2)] = np.nan
            result.append(data)
        return np.stack(result, axis=1)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setitem(
        sys.modules,
        "jpype",
        SimpleNamespace(
            JArray=lambda *args: lambda value: value,
            JDouble=float,
            JInt=int,
            JString=str,
        ),
    )
    active = set()

    def load(path):
        times, offset = json.loads(Path(path).read_text())

        def create(tag, kind):
            assert kind == "Interp"
            active.add(tag)
            return _Node(times, offset)

        nodes = SimpleNamespace(create=create, remove=active.remove)
        ds = SimpleNamespace(getType=lambda: "Solution", getString=lambda prop: "sol2")
        result = SimpleNamespace(dataset=lambda tag: ds, numerical=lambda: nodes)
        model = SimpleNamespace(
            param=lambda: SimpleNamespace(evaluate=PARAMS.__getitem__),
            result=lambda: result,
            sol=lambda tag: SimpleNamespace(getPVals=lambda: times),
        )
        return SimpleNamespace(java=model)

    def remove(model):
        assert not active

    return SimpleNamespace(load=load, remove=remove)


def segment(tmp_path, name, times, offset=0):
    path = tmp_path / name
    path.write_text(json.dumps([times, offset]))
    return path


@pytest.mark.parametrize("grid", [64, 128])
def test_two_segments_and_probes(tmp_path, client, grid):
    h5py = pytest.importorskip("h5py")
    models = [segment(tmp_path, "a.mph", [30, 30.05]), segment(tmp_path, "b.mph", [0, 0.05], 30.05)]
    target = export.export(
        client, models, tmp_path / "sequence.h5", grid=grid, stop=30.1, offsets=[0, 30.05]
    )
    with h5py.File(target, "r") as h5:
        assert h5["flow"].dtype == np.float32
        np.testing.assert_allclose(h5["condition"][:], [np.log10(PARAMS["bg_Re"]), 1, 0.72812257])
        assert h5["flow"].shape == (3, 4, 64, grid, grid)
        assert h5["flow"].attrs["channels"] == "u,v,w,p"
        assert h5["flow"].attrs["axes"] == "T,C,Z,Y,X"
        np.testing.assert_allclose(h5["t"][:], [30, 30.05, 30.1])
        np.testing.assert_allclose(h5["probes"][0, :, 0], [-30, -10, -3, 1, 2, 4])
        np.testing.assert_allclose(h5["probes"][2, 0], [-30, 0, 0.5, 30.1, 2, 3])
        np.testing.assert_allclose(
            h5["flow"][2, :, 4, 5, 6],
            [-1.2 + 6.5 * 6.4 / grid, -3.2 + 5.5 * 6.4 / grid, 0.225, 30.1],
        )
        assert h5["k"][2, 4, 5, 6] == 2
        assert h5["omega"][2, 4, 5, 6] == 3
        solid = h5["fluid_mask"][:] == 0
        assert solid[3, grid // 2, grid * 3 // 16]
        assert not solid[-1, -1, -1]
        assert not h5["flow"][0][:, solid].any()
        assert [s["count"] for s in json.loads(h5.attrs["sources"])] == [2, 1]
    with pytest.raises(FileExistsError):
        export.export(client, models, target)


@pytest.mark.parametrize(
    "times, offset, error",
    [
        ([30.1], 0, "Missing"),
        ([30.0, 30.05], 1, "Discontinuous"),
        ([30.05, 30.05], 0, "ordered"),
        ([30.0], 0, "Expected"),
    ],
)
def test_no_publication_on_invalid_times(tmp_path, client, times, offset, error):
    pytest.importorskip("h5py")
    models = [segment(tmp_path, "a.mph", [30]), segment(tmp_path, "b.mph", times, offset)]
    target = tmp_path / "reject.h5"
    with pytest.raises(ValueError, match=error):
        export.export(client, models, target, stop=30.1)
    assert not target.exists()


def test_bad_samples_are_not_silently_zeroed():
    slab = np.ones((8, 10))
    slab[2, 3] = np.nan
    with pytest.raises(ValueError, match="Nonfinite"):
        export._slab(slab, 1)
    slab[2, 3] = 1
    with pytest.raises(ValueError, match="time"):
        export._slab(slab, 3)
    slab[6, 3] = np.nan
    with pytest.raises(ValueError, match="outside"):
        export._slab(slab, 1)
    with pytest.raises(ValueError, match="GMM"):
        export._check_mask(np.array([[5.0], [0.0], [0.5]]), np.array([False]))


def test_source_immutability(client, tmp_path):
    path = segment(tmp_path, "a.mph", [30])
    with pytest.raises(ValueError, match="changed"):
        with export._load(client, path):
            path.write_text("modified")


def test_absolute_pressure_rejected(monkeypatch, client, tmp_path):
    monkeypatch.setitem(PARAMS, "bg_pout", 20.3281e6)
    path = segment(tmp_path, "a.mph", [30])
    with pytest.raises(ValueError, match="bg_pout"):
        export._conditions(client.load(path).java)
