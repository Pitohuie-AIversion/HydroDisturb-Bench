"""Offline validation of edge distributions on channel meshes."""

import numpy as np
import pytest

from hydro_disturb_bench.channel_mesh import verify_channel_edges, verify_edge_refinement

X = [0.0, 0.001, 0.25, 2.0]
Y = [0.0, 0.01, 0.1, 0.19, 0.2]


def test_matching_nonuniform_edges():
    assert verify_channel_edges(np.array(X), iter(X), Y, np.array(Y)) == 0.0


def test_two_nodes_and_custom_dimensions():
    assert verify_channel_edges([0, 3], [0, 3], [0, 1], [0, 1], length=3, height=1, atol=0) == 0.0


@pytest.mark.parametrize("other", [[0, 0.6, 1.4, 2], [0, 1.75, 1.999, 2], [0, 0.25, 2]])
def test_uniform_or_reversed_grading_and_missing_node(other):
    with pytest.raises(ValueError):
        verify_channel_edges(X, other, Y, Y)


def test_opposite_vertical_edges_can_be_symmetric_but_misaligned():
    with pytest.raises(ValueError):
        verify_channel_edges(X, X, Y, [0, 0.02, 0.1, 0.18, 0.2])


def test_both_vertical_edges_agree_but_break_reflection_symmetry():
    asymmetric = [0, 0.01, 0.12, 0.19, 0.2]
    with pytest.raises(ValueError):
        verify_channel_edges(X, X, asymmetric, asymmetric)


def test_mirror_error_on_right_edge_alone_exceeds_tolerance():
    right = [0, 0.01, 0.10075, 0.19, 0.2]
    with pytest.raises(ValueError):
        verify_channel_edges(X, X, Y, right, atol=0.001)


def test_maximum_error_includes_alignment_endpoints_and_reflection():
    eps = 2**-20
    a, b = [0, 1, 2], [0, 1 + eps, 2]
    y = [0, 0.5, 1]
    assert verify_channel_edges(a, b, y, y, height=1, atol=eps) == eps
    shifted = [eps, 1, 2 - 2 * eps]
    assert verify_channel_edges(shifted, shifted, y, y, height=1, atol=2 * eps) == 2 * eps
    off_center = [0, 0.5 + eps, 1]
    assert verify_channel_edges(a, b, y, off_center, height=1, atol=2 * eps) == 2 * eps


@pytest.mark.parametrize("bad", [[0.1, 2], [0, 1.99], [-0.01, 2.01]])
def test_identically_misplaced_horizontal_endpoints(bad):
    with pytest.raises(ValueError):
        verify_channel_edges(bad, bad, Y, Y)


def test_vertical_endpoints_must_span_the_channel():
    with pytest.raises(ValueError):
        verify_channel_edges(X, X, [0.01, 0.19], [0.01, 0.19])


@pytest.mark.parametrize(
    "bad",
    [
        None,
        2,
        [],
        [0],
        [2, 1, 0],
        [0, 0, 2],
        [0, 1, 0.9, 2],
        [0, np.nan, 2],
        [0, np.inf, 2],
        [0, True, 2],
        [0, "1", 2],
        [[0], [2]],
    ],
)
def test_invalid_nodes(bad):
    with pytest.raises(ValueError):
        verify_channel_edges(bad, bad, Y, Y)


@pytest.mark.parametrize("key", ["length", "height", "atol"])
@pytest.mark.parametrize("bad", [-1, np.nan, np.inf, None, "1", True])
def test_invalid_parameters(key, bad):
    with pytest.raises(ValueError):
        verify_channel_edges(X, X, Y, Y, **{key: bad})


@pytest.mark.parametrize("kwargs", [{"length": 0}, {"height": 0}, {"atol": 0.1}, {"atol": 1}])
def test_degenerate_size_or_overlapping_tolerance(kwargs):
    with pytest.raises(ValueError):
        verify_channel_edges(X, X, Y, Y, **kwargs)


def test_matching_wall_grids_can_refine_the_wrong_end():
    downstream = [0, 0.001, 0.25, 1.125, 2]
    assert verify_channel_edges(downstream, downstream, Y, Y) == 0
    with pytest.raises(ValueError, match="Physical edge"):
        verify_edge_refinement(X, downstream, [2, 1, 1])
    assert verify_edge_refinement(X, downstream, [1, 1, 2]) == 0


def test_inlet_refinement_accepts_small_rounding_only():
    inlet = np.array([0, 0.0005, 0.001, 0.25, 2])
    counts = np.array([2, 1, 1])
    inlet[1] += 1e-14
    assert 0 < verify_edge_refinement(X, inlet, iter(counts)) < 1e-12
    with pytest.raises(ValueError):
        verify_edge_refinement(X, inlet, counts, atol=1e-15)
    inlet[-1] += 1e-7
    with pytest.raises(ValueError):
        verify_edge_refinement(X, inlet, counts)


@pytest.mark.parametrize("bad", [None, [1], [True, 1, 1], [0, 1, 2], [1.0, 1, 1], [1, 1, 2]])
def test_invalid_subdivision_counts(bad):
    with pytest.raises(ValueError):
        verify_edge_refinement(X, X, bad)


@pytest.mark.parametrize("tol", [-1, 0.0005, np.inf, np.nan])
def test_refinement_coordinate_tolerance(tol):
    with pytest.raises(ValueError):
        verify_edge_refinement(X, X, [1, 1, 1], atol=tol)
