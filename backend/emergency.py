"""Medical emergency dispatch, concurrency queue, strikes, and fire recall models."""

from dataclasses import dataclass
from typing import Optional

from . import config, kinematics
from .models import Lift

VALID_EMERGENCY_REASONS = ("medical", "injury", "other")
VALID_VERDICTS = ("verified", "false_alarm")


@dataclass
class EmergencyCase:
    """Tracks one medical emergency request through dispatch, pickup, and exit."""

    id: int
    user_id: str
    floor: int
    reason: str
    timestamp: float
    chosen_lift: Optional[int] = None
    phase: str = "queued"  # queued | dispatched | at_pickup | transporting | completed | cancelled
    clear_car: bool = False
    passengers_delayed: int = 0
    total_delay_s: float = 0.0
    verdict: Optional[str] = None  # None | "verified" | "false_alarm"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "floor": self.floor,
            "reason": self.reason,
            "timestamp": round(self.timestamp, 2),
            "chosen_lift": self.chosen_lift,
            "phase": self.phase,
            "clear_car": self.clear_car,
            "passengers_delayed": self.passengers_delayed,
            "total_delay_s": round(self.total_delay_s, 2),
            "verdict": self.verdict,
        }


def compute_express_eta(lift: Lift, target_floor: int) -> float:
    """Finish current door cycle, then go non-stop to `target_floor`."""
    return max(0.0, float(lift.door_remaining_s)) + kinematics.travel_time_from_state(
        lift.position, lift.velocity, lift.direction, target_floor
    )


def select_emergency_lift(
    lifts: list[Lift],
    floor: int,
) -> tuple[Optional[Lift], float, bool]:
    """Select the fastest operational lift for a medical emergency.

    Prioritizes express ETA first among operational lifts whose load <= EMERG_LOAD_LIMIT,
    breaking ties by fewest passengers disrupted then lift id.
    If none satisfy EMERG_LOAD_LIMIT, relaxes the load limit and flags clear_car=True.

    Returns:
        (chosen_lift, express_eta, clear_car_needed)
    """
    candidates = [l for l in lifts if l.state == "operational"]
    if not candidates:
        return None, 0.0, False

    scored = [
        (compute_express_eta(l, floor), l.passengers, l.id, l)
        for l in candidates
    ]
    within_load = [item for item in scored if item[3].load <= config.EMERG_LOAD_LIMIT + 1e-9]

    if within_load:
        best_eta, _, _, best_lift = min(within_load, key=lambda x: (x[0], x[1], x[2]))
        return best_lift, best_eta, False

    best_eta, _, _, best_lift = min(scored, key=lambda x: (x[0], x[1], x[2]))
    return best_lift, best_eta, True


def estimate_emergency_delay(lift: Lift, pickup_floor: int, express_eta: float) -> tuple[int, float]:
    """Estimate onboard passengers delayed and total delay seconds from emergency diversion."""
    onboard = lift.passengers
    if onboard <= 0:
        return 0, 0.0
    # Approximate extra delay: diverted riders wait through express_eta + pickup dwell + trip to floor 0
    trip_to_exit = kinematics.travel_time_floors(abs(pickup_floor - config.FIRE_RECALL_FLOOR))
    per_pax_extra = express_eta + kinematics.stop_time_s(1) + trip_to_exit * 0.5
    return onboard, onboard * per_pax_extra
