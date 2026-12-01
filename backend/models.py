"""Domain models for LiftSense."""

from dataclasses import dataclass, field
from typing import Optional

from . import config

VALID_DIRECTIONS = ("up", "down", "idle")
VALID_CALL_DIRECTIONS = ("up", "down")
VALID_LIFT_STATES = ("operational", "out_of_service", "fire_recall", "emergency")
VALID_STOP_TYPES = ("drop", "pickup")


@dataclass
class Stop:
    """A single scheduled stop in a lift's route queue."""

    floor: int
    type: str  # "drop" | "pickup"
    pax: int = 1
    call_dir: Optional[str] = None  # "up" | "down" for pickups; None for drops
    reservation_id: Optional[str] = None
    user_id: Optional[str] = None
    created_at: Optional[float] = None
    dest_floor: Optional[int] = None
    is_background: bool = False

    def __post_init__(self) -> None:
        if not (config.MIN_FLOOR <= self.floor <= config.MAX_FLOOR):
            raise ValueError(f"Stop floor {self.floor} out of range [{config.MIN_FLOOR}, {config.MAX_FLOOR}]")
        if self.type not in VALID_STOP_TYPES:
            raise ValueError(f"Invalid stop type {self.type!r}; expected one of {VALID_STOP_TYPES}")
        if self.type == "pickup" and self.call_dir not in VALID_CALL_DIRECTIONS:
            raise ValueError(f"Pickup stop requires call_dir in {VALID_CALL_DIRECTIONS}, got {self.call_dir!r}")
        if self.pax < 0:
            raise ValueError(f"Stop pax must be >= 0, got {self.pax}")

    def to_dict(self) -> dict:
        """Serialize stop for API responses."""
        return {
            "floor": self.floor,
            "type": self.type,
            "pax": self.pax,
            "call_dir": self.call_dir,
            "reservation_id": self.reservation_id,
            "dest_floor": self.dest_floor,
            "is_background": self.is_background,
        }


@dataclass
class Lift:
    """Represents one elevator car and its live operational state."""

    id: int
    position: float = 0.0
    velocity: float = 0.0
    direction: str = "idle"
    state: str = "operational"
    passengers: int = 0
    stops: list[Stop] = field(default_factory=list)
    door_remaining_s: float = 0.0

    def __post_init__(self) -> None:
        if self.direction not in VALID_DIRECTIONS:
            raise ValueError(f"Invalid direction {self.direction!r}; expected one of {VALID_DIRECTIONS}")
        if self.state not in VALID_LIFT_STATES:
            raise ValueError(f"Invalid state {self.state!r}; expected one of {VALID_LIFT_STATES}")
        if self.passengers < 0:
            self.passengers = 0

    @property
    def load(self) -> float:
        """Current passenger load fraction (passengers / CAPACITY_PAX)."""
        return self.passengers / config.CAPACITY_PAX

    def set_load(self, load_fraction: float) -> None:
        """Set passengers from a fractional load using round(load * CAPACITY_PAX)."""
        clamped = max(0.0, load_fraction)
        self.passengers = round(clamped * config.CAPACITY_PAX)

    def clone(self) -> "Lift":
        """Return a deep copy of this lift and its stops for safe route simulation."""
        return Lift(
            id=self.id,
            position=self.position,
            velocity=self.velocity,
            direction=self.direction,
            state=self.state,
            passengers=self.passengers,
            stops=[
                Stop(
                    floor=s.floor,
                    type=s.type,
                    pax=s.pax,
                    call_dir=s.call_dir,
                    reservation_id=s.reservation_id,
                    user_id=s.user_id,
                    created_at=s.created_at,
                    dest_floor=s.dest_floor,
                    is_background=s.is_background,
                )
                for s in self.stops
            ],
            door_remaining_s=self.door_remaining_s,
        )

    def to_dict(self) -> dict:
        """Serialize lift state for /state responses."""
        return {
            "id": self.id,
            "position": round(self.position, 3),
            "velocity": round(self.velocity, 3),
            "direction": self.direction,
            "state": self.state,
            "passengers": self.passengers,
            "load": round(self.load, 4),
            "door_remaining_s": round(self.door_remaining_s, 2),
            "stops": [s.to_dict() for s in self.stops],
        }
