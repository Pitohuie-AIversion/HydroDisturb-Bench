"""Checks for the offline Santos cutter and input audit, independent of COMSOL."""

import struct

import numpy as np
import pytest

from hydro_disturb_bench.santos_inputs import _sampling, _water, audit_stl


def _tetrahedron():
    vertices = np.array([[-1, -1, -1], [1, -1, -1], [0, 1, -1], [0, 0, 1]], dtype=float)
    return vertices[[[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]]]


def _binary(triangles):
    data = bytearray(struct.pack("<80sI", b"test", len(triangles)))
    for a, b, c in triangles:
        normal = np.cross(b - a, c - a)
        normal /= np.linalg.norm(normal)
        data.extend(struct.pack("<12fH", *normal, *a, *b, *c, 0))
    return data


@pytest.mark.parametrize(("invert_z", "exposed"), [(False, 1 / 6), (True, 7 / 6)])
def test_bed_clip_both_orientations(invert_z, exposed):
    tri = _tetrahedron()
    if invert_z:
        tri = tri[:, ::-1] * [1, 1, -1]
    report, _ = audit_stl(_binary(tri))
    assert report["closed_bed_loops"] == 1
    assert report["bed_segments"] == 3
    assert report["contact_area_m2"] == pytest.approx(0.5)
    assert report["full_volume_m3"] == pytest.approx(4 / 3)
    assert report["exposed_volume_m3"] == pytest.approx(exposed)


def test_open_reversed_disconnected_and_floating_cutters():
    tri = _tetrahedron()
    inconsistent = tri.copy()
    inconsistent[0] = tri[0, ::-1]
    for broken, reason in (
        (tri[1:], "Open"),
        (tri[:, ::-1], "inward"),
        (inconsistent, "winding"),
        (np.concatenate([tri, tri + [3, 0, 0]]), "topology"),
        (tri + [0, 0, 2], "No bed intersection"),
    ):
        with pytest.raises(ValueError, match=reason):
            audit_stl(_binary(broken))


def test_normal_and_length_fail_closed():
    data = _binary(_tetrahedron())
    with pytest.raises(ValueError, match="count"):
        audit_stl(data[:-1])
    data[84:96] = bytes(12)
    with pytest.raises(ValueError, match="normal"):
        audit_stl(data)


def test_rounding_does_not_change_the_reference():
    params = dict(
        depth=2000,
        Tref=276.87,
        SP=34.93,
        Pabs=20.3281,
        rho=1037,
        mu=0.001647,
        B=0.72812257,
        U=1,
        pout=0,
    )
    checks = """depth_m,latitude_deg,T_C,SP 2000 -25 3.72 34.93
sea_dbar,absolute_MPa 2022.6777047049177 20.328102047049175
rho_kg_m3,mu_Pa_s,nu_m2_s 1036.9918787026006 0.0016474043501422044 1.588637658573857e-06
Re_U1_B0.72812257 458331.4301221125"""
    report = _water(params, checks)
    assert report["model"]["Re_B"] == pytest.approx(458447.544074)
    assert report["reference"]["Re_B"] == pytest.approx(458331.430122)
    with pytest.raises(ValueError, match="rounding"):
        _water(dict(params, mu=0.001648), checks)
    with pytest.raises(ValueError, match="mismatch"):
        _water(dict(params, SP=35), checks)


def test_roi_axes_and_upstream_probes():
    params = dict(
        rx=-1.2,
        ry=-3.2,
        rz=0,
        Nroi=64,
        dx=0.1,
        dy=0.1,
        dz=0.05,
        Lx=70,
        Ly=30,
        Lz=18,
        z0=0,
        keep=60,
        dt=0.05,
        dtmax=0.025,
        U=1,
        B=0.72812257,
        warm=30,
        Nx2=128,
        Ny2=128,
        Nz2=64,
        dx2=0.05,
        dy2=0.05,
        dz2=0.05,
    )
    probes = """id,x_m,y_m,z_m,region
P1,-30,0,0.5,upstream
P2,-10,0,0.5,upstream
P3,-3,0,0.5,upstream
P4,1,0,0.5,wake
P5,2,0,0.5,wake
P6,4,0,0.5,wake"""
    stl = {"width_m": 0.72812259}
    result = _sampling(params, probes, stl)
    assert result["time"]["pairs_at_1_3_5_s"] == [1181, 1141, 1101]
    assert result["grids"]["interface"]["first_xyz_m"] == [-1.15, -3.15, 0.025]
    assert result["grids"]["candidate"]["shape_TCZYX"] == [1201, 4, 64, 128, 128]
    with pytest.raises(ValueError, match="extents"):
        _sampling(dict(params, dx2=0.1), probes, stl)
    with pytest.raises(ValueError, match="probe"):
        _sampling(params, probes.replace("-30", "-1"), stl)
    with pytest.raises(ValueError, match="schedule"):
        _sampling(dict(params, keep=60.03), probes, stl)
