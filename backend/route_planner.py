"""LOOK/SCAN route planner and full-route simulator for LiftSense."""

from dataclasses import dataclass
from typing import Optional

from . import config, kinematics
from .models import Lift, Stop


@dataclass
class RouteStepRecord:
    """Simulated arrival and departure timing for one stop floor."""

    floor: int
    direction: str
    arrival_s: float
    departure_s: float
    stops_served: list[Stop]


@dataclass
class RouteEvaluation:
    """Full metrics produced by simulating a lift route with a candidate call."""

    eta: float
    load_at_arrival: float
    passengers_at_arrival: int
    stops_before: int
    stops_after: int
    ride_time: Optional[float]
    ride_extra: float
    disruption: float
    ordered_stops: list[Stop]
    timeline: list[RouteStepRecord]

    @property
    def effective_ride_s(self) -> float:
        """Return simulated ride_time when destination is known, else ride_extra."""
        return self.ride_time if self.ride_time is not None else self.ride_extra


def _opposite_dir(direction: str) -> str:
    return "down" if direction == "up" else "up"


def _pick_initial_direction(pos: float, stops: list[Stop]) -> str:
    """Choose initial direction for an idle lift based on its nearest stop."""
    nearest = min(stops, key=lambda s: (abs(s.floor - pos), 0 if s.floor >= pos else 1))
    if nearest.floor > pos + 1e-6:
        return "up"
    if nearest.floor < pos - 1e-6:
        return "down"
    if nearest.type == "pickup" and nearest.call_dir:
        return nearest.call_dir
    return "up"


def simulate_stops(
    lift: Lift,
    stops: list[Stop],
    candidate_pickup: Optional[Stop] = None,
    candidate_dest: Optional[Stop] = None,
) -> tuple[list[RouteStepRecord], dict[int, float]]:
    """Simulate a lift serving `stops` under LOOK/SCAN order.

    If `candidate_dest` is provided alongside `candidate_pickup`, `candidate_dest`
    only becomes eligible after `candidate_pickup` is served.

    Returns:
        (timeline, drop_arrivals_by_id): timeline of floor visits and a mapping
        from `id(stop)` -> arrival time (s) for every `drop` stop.
    """
    pos = float(lift.position)
    vel = abs(float(lift.velocity))
    cur_dir = lift.direction
    t = 0.0

    # If doors are currently open/cycling at a floor, wait out remaining door time
    # before departing to any other floor.
    door_wait = max(0.0, float(lift.door_remaining_s))

    remaining: list[Stop] = list(stops)
    deferred_dest: Optional[Stop] = candidate_dest
    if candidate_pickup is not None and candidate_pickup not in remaining:
        remaining.append(candidate_pickup)

    timeline: list[RouteStepRecord] = []
    drop_arrivals: dict[int, float] = {}

    if not remaining and deferred_dest is None:
        return timeline, drop_arrivals

    # Guard against infinite loops on malformed states
    max_iters = max(20, (len(remaining) + 2) * 6)
    iters = 0

    while remaining and iters < max_iters:
        iters += 1
        if cur_dir == "idle":
            cur_dir = _pick_initial_direction(pos, remaining)

        ahead = [
            s for s in remaining
            if kinematics.can_stop_at_floor(pos, vel, cur_dir, s.floor)
        ]

        if not ahead:
            # No stoppable floors ahead in cur_dir: brake if moving, then reverse.
            if vel > 1e-6:
                d_brake_floors = kinematics.braking_distance_floors(vel)
                t += door_wait + vel / config.ACCEL
                door_wait = 0.0
                pos = pos + d_brake_floors if cur_dir == "up" else pos - d_brake_floors
                vel = 0.0
            cur_dir = _opposite_dir(cur_dir)
            continue

        furthest_floor = (
            max(s.floor for s in ahead) if cur_dir == "up" else min(s.floor for s in ahead)
        )
        compatible = [
            s for s in ahead
            if s.type == "drop" or s.call_dir == cur_dir
        ]

        turnaround_reversal = False
        if compatible:
            target_floor = (
                min(s.floor for s in compatible)
                if cur_dir == "up"
                else max(s.floor for s in compatible)
            )
            at_furthest = (target_floor == furthest_floor)
        else:
            # Only opposite-direction hall calls ahead: travel to the furthest one,
            # reverse at that turnaround point, and serve it in the new direction.
            target_floor = furthest_floor
            at_furthest = True
            turnaround_reversal = True

        # Travel to target_floor
        at_same_floor = abs(target_floor - pos) <= 1e-6 and vel <= 1e-6
        if at_same_floor:
            arrival_s = t
            # If doors are already open at this exact floor, passengers board/alight
            # within the remaining door time rather than starting a fresh door cycle.
            if door_wait > 0.0:
                departure_s = t + door_wait
                door_wait = 0.0
            else:
                # Determine stops served at this floor
                departure_s = None  # computed below
        else:
            if door_wait > 0.0:
                t += door_wait
                door_wait = 0.0
                vel = 0.0
            travel_s = kinematics.travel_time_from_state(pos, vel, cur_dir, target_floor)
            t += travel_s
            arrival_s = t
            pos = float(target_floor)
            vel = 0.0
            departure_s = None

        if turnaround_reversal:
            cur_dir = _opposite_dir(cur_dir)

        # Collect all stops served during this stop at target_floor:
        # 1) drops at target_floor
        # 2) pickups at target_floor matching cur_dir
        # 3) if at_furthest and no remaining stops exist beyond target_floor in cur_dir,
        #    reverse at turnaround and also serve opposite-dir pickups at target_floor.
        served: list[Stop] = []
        drops_here = [s for s in remaining if s.floor == target_floor and s.type == "drop"]
        same_dir_pickups = [
            s for s in remaining
            if s.floor == target_floor and s.type == "pickup" and s.call_dir == cur_dir
        ]
        served.extend(drops_here)
        served.extend(same_dir_pickups)

        # Check if target_floor is a turnaround point (no remaining stops beyond it in cur_dir)
        still_remaining = [s for s in remaining if s not in served]
        has_beyond = any(
            (s.floor > target_floor if cur_dir == "up" else s.floor < target_floor)
            for s in still_remaining
        )
        # Also consider deferred destination: if candidate_pickup is served here and
        # dest is beyond target_floor in cur_dir, it won't turn around here.
        pickup_served_now = candidate_pickup is not None and candidate_pickup in served
        if pickup_served_now and deferred_dest is not None:
            still_remaining_with_dest = still_remaining + [deferred_dest]
            has_beyond = any(
                (s.floor > target_floor if cur_dir == "up" else s.floor < target_floor)
                for s in still_remaining_with_dest
            )

        if not has_beyond and still_remaining:
            opp_dir = _opposite_dir(cur_dir)
            opp_pickups_here = [
                s for s in still_remaining
                if s.floor == target_floor and s.type == "pickup" and s.call_dir == opp_dir
            ]
            if opp_pickups_here:
                cur_dir = opp_dir
                served.extend(opp_pickups_here)
                still_remaining = [s for s in still_remaining if s not in opp_pickups_here]

        remaining = still_remaining

        # Activate deferred destination once candidate_pickup has been served
        if deferred_dest is not None and candidate_pickup in served:
            remaining.append(deferred_dest)
            deferred_dest = None

        for s in served:
            if s.type == "drop":
                drop_arrivals[id(s)] = arrival_s

        pax_changing = sum(s.pax for s in served)
        if departure_s is None:
            departure_s = arrival_s + kinematics.stop_time_s(pax_changing)

        t = departure_s
        timeline.append(
            RouteStepRecord(
                floor=target_floor,
                direction=cur_dir,
                arrival_s=arrival_s,
                departure_s=departure_s,
                stops_served=served,
            )
        )

    return timeline, drop_arrivals


def evaluate_call(
    lift: Lift,
    call_floor: int,
    call_dir: str,
    call_pax: int = 1,
    dest_floor: Optional[int] = None,
) -> RouteEvaluation:
    """Insert a hall call into `lift`'s LOOK/SCAN route and simulate all metrics."""
    # Baseline simulation without the new call (for disruption calculation)
    _, baseline_drop_arrivals = simulate_stops(lift, lift.stops)

    candidate_pickup = Stop(floor=call_floor, type="pickup", pax=call_pax, call_dir=call_dir)
    candidate_dest = (
        Stop(floor=dest_floor, type="drop", pax=call_pax)
        if dest_floor is not None and dest_floor != call_floor
        else None
    )

    timeline, new_drop_arrivals = simulate_stops(
        lift,
        lift.stops,
        candidate_pickup=candidate_pickup,
        candidate_dest=candidate_dest,
    )

    # Walk timeline to compute ETA, load_at_arrival, stops_before, stops_after, ride_time
    onboard = int(lift.passengers)
    eta = 0.0
    t_depart_call = 0.0
    passengers_at_arrival = onboard
    stops_before = 0
    pickup_idx: Optional[int] = None

    for idx, step in enumerate(timeline):
        if candidate_pickup in step.stops_served:
            pickup_idx = idx
            eta = step.arrival_s
            t_depart_call = step.departure_s
            # Drops at this floor alight before the new caller boards;
            # existing pickups at this floor before the candidate also board.
            drops_here = sum(s.pax for s in step.stops_served if s.type == "drop")
            other_pickups_here = sum(
                s.pax for s in step.stops_served
                if s.type == "pickup" and s is not candidate_pickup
            )
            passengers_at_arrival = max(0, onboard - drops_here + other_pickups_here)
            break

        stops_before += 1
        drops = sum(s.pax for s in step.stops_served if s.type == "drop")
        pickups = sum(s.pax for s in step.stops_served if s.type == "pickup")
        onboard = max(0, onboard - drops + pickups)

    # Count stops after pickup in the same direction (excluding candidate_dest itself)
    stops_after = 0
    ride_extra = 0.0
    if pickup_idx is not None:
        for step in timeline[pickup_idx + 1:]:
            if step.direction != call_dir:
                break
            non_dest_stops = [s for s in step.stops_served if s is not candidate_dest]
            if non_dest_stops:
                stops_after += 1
                pax_here = sum(s.pax for s in step.stops_served)
                ride_extra += kinematics.stop_time_s(pax_here) * config.RIDE_EXTRA_FACTOR
            if candidate_dest is not None and candidate_dest in step.stops_served:
                break

    ride_time: Optional[float] = None
    if dest_floor is not None:
        if dest_floor == call_floor:
            ride_time = 0.0
        elif candidate_dest is not None and id(candidate_dest) in new_drop_arrivals:
            ride_time = max(0.0, new_drop_arrivals[id(candidate_dest)] - t_depart_call)
            ride_extra = 0.0

    # Disruption: sum over existing onboard drop stops of extra delay added by this call
    disruption = 0.0
    for stop in lift.stops:
        if stop.type == "drop":
            sid = id(stop)
            if sid in baseline_drop_arrivals and sid in new_drop_arrivals:
                delay = max(0.0, new_drop_arrivals[sid] - baseline_drop_arrivals[sid])
                disruption += delay * stop.pax

    ordered_stops = [s for step in timeline for s in step.stops_served]
    load_at_arrival = passengers_at_arrival / config.CAPACITY_PAX

    return RouteEvaluation(
        eta=eta,
        load_at_arrival=load_at_arrival,
        passengers_at_arrival=passengers_at_arrival,
        stops_before=stops_before,
        stops_after=stops_after,
        ride_time=ride_time,
        ride_extra=ride_extra,
        disruption=disruption,
        ordered_stops=ordered_stops,
        timeline=timeline,
    )
