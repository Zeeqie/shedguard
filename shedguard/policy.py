"""Shedding policy: a pure function from (priority, CPU utilisation, bands) to a decision.

No clock, no I/O, no module state is read. The caller passes everything in, so the
policy can be tested exhaustively with plain numbers.

u is pod CPU divided by the pod's CPU request (1.0 = 100% of request), as measured by
shedguard.cpu. Bands are pre-registered in experiments/PLAN.md:

    u <= 0.70   shed nothing (HPA target: the autoscaler must still see the load)
    u >  0.70   shed BULK
    u >  0.80   + BEST_EFFORT
    u >  0.90   + DEGRADED
    u >  0.97   + CRITICAL (last)
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

# Thresholds are rounded to this many decimals after an offset is applied, so that
# 0.70 - 0.20 is exactly 0.50 and not 0.49999999999999994 (which would shed at u = 0.50).
_THRESHOLD_DECIMALS = 6


class Priority(IntEnum):
    """Higher value = more important = shed later."""

    BULK = 0
    BEST_EFFORT = 1
    DEGRADED = 2
    CRITICAL = 3


@dataclass(frozen=True)
class Bands:
    """Shed a priority when u is strictly greater than its threshold."""

    bulk: float = 0.70
    best_effort: float = 0.80
    degraded: float = 0.90
    critical: float = 0.97

    def __post_init__(self) -> None:
        order = (self.bulk, self.best_effort, self.degraded, self.critical)
        if not all(a < b for a, b in zip(order, order[1:])):
            raise ValueError(f"band thresholds must be strictly increasing, got {order}")

    def threshold(self, priority: Priority) -> float:
        return {
            Priority.BULK: self.bulk,
            Priority.BEST_EFFORT: self.best_effort,
            Priority.DEGRADED: self.degraded,
            Priority.CRITICAL: self.critical,
        }[priority]

    def with_offset(self, offset: float) -> Bands:
        """Move every edge by the same amount (E4 ON-LOW uses -0.20)."""

        def move(x: float) -> float:
            return round(x + offset, _THRESHOLD_DECIMALS)

        return Bands(
            bulk=move(self.bulk),
            best_effort=move(self.best_effort),
            degraded=move(self.degraded),
            critical=move(self.critical),
        )


DEFAULT_BANDS = Bands()


def should_shed(priority: Priority, u: float, bands: Bands) -> bool:
    """True if a request of this priority must be rejected at utilisation u.

    Strictly greater than: u exactly at a threshold is not shed, so u = 0.70 (the HPA
    target) sheds nothing. A NaN u compares False and therefore never sheds.
    """
    return u > bands.threshold(priority)
