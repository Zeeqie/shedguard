import math

import pytest

from shedguard.policy import DEFAULT_BANDS, Bands, Priority, should_shed

ALL = set(Priority)
NONE: set[Priority] = set()
B = {Priority.BULK}
B_BE = {Priority.BULK, Priority.BEST_EFFORT}
B_BE_D = {Priority.BULK, Priority.BEST_EFFORT, Priority.DEGRADED}

# u grid 0.000 .. 1.200 built from integers, so 0.70, 0.80, ... are the exact literals.
GRID = [i / 1000 for i in range(0, 1201)]
GRID_FINE = [i / 10000 for i in range(0, 12001)]


def shed_set(u: float, bands: Bands = DEFAULT_BANDS) -> set[Priority]:
    return {p for p in Priority if should_shed(p, u, bands)}


def test_priority_order():
    assert Priority.CRITICAL > Priority.DEGRADED > Priority.BEST_EFFORT > Priority.BULK


def test_default_band_edges_match_plan():
    assert (DEFAULT_BANDS.bulk, DEFAULT_BANDS.best_effort, DEFAULT_BANDS.degraded,
            DEFAULT_BANDS.critical) == (0.70, 0.80, 0.90, 0.97)


@pytest.mark.parametrize(
    ("u", "expected"),
    [
        (0.0, NONE),
        (0.35, NONE),
        (0.6999, NONE),
        (0.70, NONE),  # exactly the HPA target: nothing shed
        (0.7001, B),
        (0.75, B),
        (0.80, B),
        (0.8001, B_BE),
        (0.85, B_BE),
        (0.90, B_BE),
        (0.9001, B_BE_D),
        (0.95, B_BE_D),
        (0.97, B_BE_D),
        (0.9701, ALL),
        (1.0, ALL),
        (1.5, ALL),
    ],
)
def test_bands_and_exact_edges(u, expected):
    assert shed_set(u) == expected


def test_nothing_shed_at_or_below_hpa_target():
    below = [u for u in GRID_FINE if u <= 0.70]
    assert below[-1] == 0.70
    for u in below:
        assert shed_set(u) == NONE, u


def test_something_is_shed_just_above_target():
    assert shed_set(0.70 + 1e-9) == B


def test_shed_set_is_a_prefix_of_the_priority_order():
    # A priority is shed only if every lower priority is also shed.
    for u in GRID:
        shed = shed_set(u)
        for p in shed:
            assert all(q in shed for q in Priority if q < p), (u, shed)


def test_critical_is_shed_last():
    for u in GRID:
        if should_shed(Priority.CRITICAL, u, DEFAULT_BANDS):
            assert shed_set(u) == ALL, u
        if u <= 0.97:
            assert not should_shed(Priority.CRITICAL, u, DEFAULT_BANDS), u


def test_critical_not_shed_while_lower_priorities_are():
    for u in (0.75, 0.85, 0.95, 0.97):
        assert should_shed(Priority.BULK, u, DEFAULT_BANDS)
        assert not should_shed(Priority.CRITICAL, u, DEFAULT_BANDS)


def test_monotonic_higher_u_never_sheds_less():
    previous: set[Priority] = set()
    for u in GRID_FINE:
        current = shed_set(u)
        assert previous <= current, u
        previous = current


def test_nan_never_sheds():
    assert shed_set(math.nan) == NONE


# --- offset (E4 ON-LOW = -0.20) ---

LOW = DEFAULT_BANDS.with_offset(-0.20)


def test_offset_moves_every_edge_exactly():
    assert (LOW.bulk, LOW.best_effort, LOW.degraded, LOW.critical) == (0.50, 0.60, 0.70, 0.77)


@pytest.mark.parametrize(
    ("u", "expected"),
    [
        (0.50, NONE),
        (0.5001, B),
        (0.60, B),
        (0.6001, B_BE),
        (0.70, B_BE),
        (0.7001, B_BE_D),
        (0.77, B_BE_D),
        (0.7701, ALL),
    ],
)
def test_offset_edges(u, expected):
    assert shed_set(u, LOW) == expected


def test_offset_low_sheds_below_hpa_target():
    # The point of E4: ON-LOW sheds at u values the correct bands leave alone.
    assert shed_set(0.65, LOW) == B_BE
    assert shed_set(0.65) == NONE


def test_zero_offset_is_identity():
    assert DEFAULT_BANDS.with_offset(0.0) == DEFAULT_BANDS


def test_bands_must_be_strictly_increasing():
    with pytest.raises(ValueError):
        Bands(bulk=0.80, best_effort=0.80, degraded=0.90, critical=0.97)
    with pytest.raises(ValueError):
        Bands(bulk=0.97, best_effort=0.90, degraded=0.80, critical=0.70)
