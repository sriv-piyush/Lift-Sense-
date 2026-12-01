"""Kinematic travel-time, braking-distance, and stop-dwell calculations."""

import math

from . import config


def braking_distance_m(velocity: float) -> float:
    """Return stopping distance in meters for a lift moving at `velocity` m/s."""
    v = abs(velocity)
    return (v * v) / (2.0 * config.ACCEL)


def braking_distance_floors(velocity: float) -> float:
    """Return stopping distance in floors for a lift moving at `velocity` m/s."""
    return braking_distance_m(velocity) / config.FLOOR_HEIGHT_M


def reaches_cruise_speed(distance_m: float) -> bool:
    """Return True if a rest-to-rest trip of `distance_m` reaches V_MAX."""
    d_acc = (config.V_MAX * config.V_MAX) / (2.0 * config.ACCEL)
    return distance_m >= 2.0 * d_acc


def travel_time_m(distance_m: float) -> float:
    """Trapezoidal (or triangular) rest-to-rest travel time in seconds."""
    if distance_m <= 0.0:
        return 0.0
    d_acc = (config.V_MAX * config.V_MAX) / (2.0 * config.ACCEL)
    if distance_m >= 2.0 * d_acc:
        return (2.0 * config.V_MAX / config.ACCEL) + (distance_m - 2.0 * d_acc) / config.V_MAX
    return 2.0 * math.sqrt(distance_m / config.ACCEL)


def travel_time_floors(floors_delta: float) -> float:
    """Rest-to-rest travel time across `floors_delta` floors."""
    return travel_time_m(abs(floors_delta) * config.FLOOR_HEIGHT_M)


def can_stop_at_floor(position: float, velocity: float, direction: str, target_floor: int) -> bool:
    """Return True if the lift can safely stop at `target_floor` in its current pass.

    A moving lift cannot stop at a floor closer than V^2 / (2 * ACCEL) ahead;
    such floors are treated as already passed.
    """
    if direction == "idle":
        return True
    d_brake_floors = braking_distance_floors(velocity)
    if direction == "up":
        return target_floor >= position + d_brake_floors - 1e-6
    if direction == "down":
        return target_floor <= position - d_brake_floors + 1e-6
    return True


def travel_time_from_state(
    position: float,
    velocity: float,
    direction: str,
    target_floor: float,
) -> float:
    """Compute time in seconds to travel from current state and stop at `target_floor`."""
    if abs(target_floor - position) <= 1e-6 and abs(velocity) <= 1e-6:
        return 0.0

    v = min(abs(velocity), config.V_MAX)
    if direction == "idle" or v <= 1e-6:
        return travel_time_m(abs(target_floor - position) * config.FLOOR_HEIGHT_M)

    moving_toward = (
        (direction == "up" and target_floor >= position - 1e-6)
        or (direction == "down" and target_floor <= position + 1e-6)
    )
    d_m = abs(target_floor - position) * config.FLOOR_HEIGHT_M
    d_brake = braking_distance_m(v)

    if moving_toward and d_m >= d_brake - 1e-6:
        if d_m <= d_brake + 1e-6:
            return v / config.ACCEL
        d_reach_vmax = (2.0 * config.V_MAX * config.V_MAX - v * v) / (2.0 * config.ACCEL)
        if d_m >= d_reach_vmax:
            t_accel = (config.V_MAX - v) / config.ACCEL
            t_decel = config.V_MAX / config.ACCEL
            t_cruise = (d_m - d_reach_vmax) / config.V_MAX
            return t_accel + t_cruise + t_decel
        v_peak = math.sqrt(config.ACCEL * d_m + 0.5 * v * v)
        return (v_peak - v) / config.ACCEL + v_peak / config.ACCEL

    # Target is behind or inside braking distance: brake to a halt, then travel back.
    stop_offset = d_brake / config.FLOOR_HEIGHT_M
    stop_pos = position + stop_offset if direction == "up" else position - stop_offset
    t_brake = v / config.ACCEL
    return t_brake + travel_time_m(abs(target_floor - stop_pos) * config.FLOOR_HEIGHT_M)


def stop_time_s(pax_changing: int) -> float:
    """Total time spent stopped at a floor (door open + dwell + door close)."""
    return (
        config.DOOR_OPEN_S
        + config.DOOR_CLOSE_S
        + config.DWELL_BASE_S
        + config.DWELL_PER_PAX_S * max(0, pax_changing)
    )
