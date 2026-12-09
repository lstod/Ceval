"""kappa, wilson and consensus against hand-computed values and, where present, scipy."""

from __future__ import annotations

import pytest

from rubric.validation import heldout

T, F = True, False


def test_kappa_values():
    assert heldout.kappa([T, T, F, F], [T, F, F, F]) == 0.5
    assert heldout.kappa([T, T, T], [T, T, T]) == 1.0
    assert heldout.kappa([F, F], [F, F]) == 1.0
    assert heldout.kappa([T, T, T], [F, F, F]) == 0.0
    assert heldout.kappa([], []) is None


@pytest.mark.parametrize(
    "k, n, expected",
    [
        (14, 15, [0.7018, 0.9881]),
        (8, 10, [0.4902, 0.9433]),
        (0, 10, [0.0, 0.2775]),
        (10, 10, [0.7225, 1.0]),
        (30, 36, [0.6811, 0.9213]),
    ],
)
def test_wilson_values(k, n, expected):
    assert [round(x, 4) for x in heldout.wilson(k, n)] == expected


def test_wilson_formula_and_z():
    z = heldout.Z95
    assert round(z, 6) == 1.959964
    k, n = 23, 31
    p = k / n
    lo = (p + z * z / (2 * n) - z * (p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / (1 + z * z / n)
    hi = (p + z * z / (2 * n) + z * (p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / (1 + z * z / n)
    assert heldout.wilson(k, n) == pytest.approx([lo, hi], abs=1e-15)
    # The rounded z gives the same interval to far below the 4 dp anything reports.
    assert heldout.wilson(k, n, z=1.959964) == pytest.approx([lo, hi], abs=1e-8)


def test_wilson_of_nothing_is_none():
    assert heldout.wilson(0, 0) is None


@pytest.mark.parametrize("k, n", [(14, 15), (8, 10), (0, 10), (10, 10), (30, 36), (1, 3), (17, 34)])
def test_wilson_matches_scipy(k, n):
    stats = pytest.importorskip("scipy.stats")
    ci = stats.binomtest(k, n).proportion_ci(method="wilson")
    lo, hi = heldout.wilson(k, n)
    assert abs(lo - ci.low) < 1e-9
    assert abs(hi - ci.high) < 1e-9


def test_consensus():
    assert heldout.consensus(T, T) is T
    assert heldout.consensus(F, F) is F
    assert heldout.consensus(T, F) is None
    assert heldout.consensus(F, T) is None
