"""Time-based elevator simulation engine (single source of truth)."""

import math
import random
import threading
import time
from typing import Optional

from . import config, kinematics, route_planner
from .dispatcher import Dispatcher, ValidationError
from .emergency import (
    EmergencyCase,
    VALID_EMERGENCY_REASONS,
    VALID_VERDICTS,
    estimate_emergency_delay,
    select_emergency_lift,
)
from .models import Lift, Stop, VALID_DIRECTIONS, VALID_LIFT_STATES, VALID_STOP_TYPES

VALID_TRAFFIC_MODES = ("interfloor", "up-peak", "down-peak", "random")


class EmergencyRejectedError(Exception):
    """Raised when a medical emergency request is rejected by policy or state."""

    def __init__(self, message: str, status_code: int = 400, code: str = "rejected") -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


class SimulationEngine:
    """Thread-safe elevator simulation engine and state store."""

    def __init__(
        self,
        auto_start: bool = False,
        background_traffic: bool = True,
        seed: int = config.SIM_SEED,
        track_events: bool = False,
    ) -> None:
        self.lock = threading.Lock()
        self.sim_time: float = 0.0
        self.sim_speed: int = config.SIM_SPEED
        self.traffic_mode: str = "interfloor"
        self.background_traffic: bool = background_traffic
        self.track_events: bool = track_events
        self.pickup_events: list[dict] = []
        self.fire_active: bool = False
        self.fire_floor: Optional[int] = None
        self.fire_recall_floor: Optional[int] = None
        self.fire_log: list[dict] = []

        self.emergency_cases: list[EmergencyCase] = []
        self.emergency_queue: list[int] = []
        self.user_last_emergency: dict[str, float] = {}
        self.user_strikes: dict[str, int] = {}
        self._next_emergency_id: int = 1
        self._emergency_by_lift: dict[int, int] = {}
        self._fire_turnaround_floor: dict[int, Optional[int]] = {}

        self.dispatcher = Dispatcher(clock=lambda: self.sim_time)
        self.lifts: list[Lift] = [
            Lift(
                id=i,
                position=float(config.IDLE_PARK_FLOORS.get(i, 0)),
                velocity=0.0,
                direction="idle",
                state="operational",
                passengers=0,
                stops=[],
            )
            for i in range(1, config.NUM_LIFTS + 1)
        ]

        # Deterministic per-lift seeded RNGs and background path cursors
        self._rngs: dict[int, random.Random] = {
            i: random.Random(seed + i * 101) for i in range(1, config.NUM_LIFTS + 1)
        }
        self._path_indices: dict[int, int] = {i: 0 for i in range(1, config.NUM_LIFTS + 1)}
        self._idle_cooldown: dict[int, float] = {i: 0.0 for i in range(1, config.NUM_LIFTS + 1)}

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        if auto_start:
            self.start()

    def start(self) -> None:
        """Start the background simulation thread if not already running."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="liftsense-sim", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        """Stop the background simulation thread cleanly."""
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._thread = None

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            tick_start = time.monotonic()
            with self.lock:
                steps = max(1, int(self.sim_speed))
                for _ in range(steps):
                    self._step_locked(config.SIM_TICK_S)
            elapsed = time.monotonic() - tick_start
            sleep_for = max(0.01, config.SIM_TICK_S - elapsed)
            self._stop_event.wait(sleep_for)

    def step(self, dt: float = config.SIM_TICK_S) -> None:
        """Advance simulation by `dt` simulated seconds (thread-safe)."""
        with self.lock:
            self._step_locked(dt)

    def _enqueue_background_trip(self, lift: Lift) -> None:
        """Insert the next deterministic seeded trip into an idle operational lift."""
        path = config.BACKGROUND_PATHS.get(lift.id, [0, 10])
        idx = self._path_indices[lift.id] % len(path)
        self._path_indices[lift.id] = idx + 1
        rng = self._rngs[lift.id]

        current_floor = round(lift.position)
        next_target = path[idx]

        if self.traffic_mode == "up-peak":
            pickup_floor = 0
            drop_floor = next_target if next_target != 0 else rng.randint(2, config.MAX_FLOOR)
            call_dir = "up"
        elif self.traffic_mode == "down-peak":
            pickup_floor = next_target if next_target != 0 else rng.randint(2, config.MAX_FLOOR)
            drop_floor = 0
            call_dir = "down"
        elif self.traffic_mode == "random":
            pickup_floor = rng.randint(config.MIN_FLOOR, config.MAX_FLOOR)
            drop_floor = rng.randint(config.MIN_FLOOR, config.MAX_FLOOR)
            while drop_floor == pickup_floor:
                drop_floor = rng.randint(config.MIN_FLOOR, config.MAX_FLOOR)
            call_dir = "up" if drop_floor > pickup_floor else "down"
        else:
            pickup_floor = current_floor
            drop_floor = next_target
            if drop_floor == pickup_floor:
                next_idx = self._path_indices[lift.id] % len(path)
                self._path_indices[lift.id] = next_idx + 1
                drop_floor = path[next_idx]
            call_dir = "up" if drop_floor > pickup_floor else "down"

        max_add = max(0, config.CAPACITY_PAX - lift.passengers - 2)
        pax = rng.randint(1, min(3, max(1, max_add))) if max_add >= 1 else 0

        if pax > 0:
            lift.stops.append(
                Stop(
                    floor=pickup_floor,
                    type="pickup",
                    pax=pax,
                    call_dir=call_dir,
                    dest_floor=drop_floor,
                    is_background=True,
                )
            )
        elif lift.passengers > 0:
            drop_pax = min(lift.passengers, rng.randint(1, 3))
            lift.stops.append(
                Stop(
                    floor=drop_floor,
                    type="drop",
                    pax=drop_pax,
                    is_background=True,
                )
            )

    def _step_locked(self, dt: float) -> None:
        self.sim_time += dt
        self.dispatcher.reevaluate_reservations(self.lifts, fire_active=self.fire_active)
        for lift in self.lifts:
            self._advance_lift(lift, dt)

    def _move_toward_floor_nonstop(
        self,
        lift: Lift,
        target_floor: float,
        dt: float,
        allow_wrong_way_brake: bool = True,
    ) -> bool:
        """Advance lift kinematically toward `target_floor`. Returns True upon arrival."""
        if abs(target_floor - lift.position) <= 1e-3 and lift.velocity <= 1e-3:
            lift.position = float(target_floor)
            lift.velocity = 0.0
            return True

        if allow_wrong_way_brake:
            moving_wrong_way = (
                lift.velocity > 1e-4
                and (
                    (lift.direction == "up" and target_floor < lift.position - 1e-4)
                    or (lift.direction == "down" and target_floor > lift.position + 1e-4)
                    or not kinematics.can_stop_at_floor(
                        lift.position, lift.velocity, lift.direction, round(target_floor)
                    )
                )
            )
            if moving_wrong_way:
                v_new = max(0.0, lift.velocity - config.ACCEL * dt)
                step_m = 0.5 * (lift.velocity + v_new) * dt
                delta_floors = step_m / config.FLOOR_HEIGHT_M
                lift.position += delta_floors if lift.direction == "up" else -delta_floors
                lift.position = max(float(config.MIN_FLOOR), min(float(config.MAX_FLOOR), lift.position))
                lift.velocity = v_new
                if lift.velocity <= 1e-4:
                    lift.velocity = 0.0
                    lift.direction = "up" if target_floor > lift.position else "down"
                return False

        if lift.direction == "idle":
            lift.direction = "up" if target_floor > lift.position else "down"

        d_rem_m = abs(target_floor - lift.position) * config.FLOOR_HEIGHT_M
        d_brake_m = kinematics.braking_distance_m(lift.velocity)

        if d_rem_m <= 0.05 and lift.velocity <= config.ACCEL * dt + 1e-4:
            lift.position = float(target_floor)
            lift.velocity = 0.0
            return True

        if d_rem_m <= d_brake_m + 0.05 and lift.velocity > 0.0:
            decel = min(config.ACCEL, (lift.velocity * lift.velocity) / (2.0 * max(d_rem_m, 1e-4)))
            decel = max(decel, config.ACCEL * 0.5)
            v_new = max(0.0, lift.velocity - decel * dt)
            step_m = min(d_rem_m, 0.5 * (lift.velocity + v_new) * dt)
            if v_new <= 1e-4 and (d_rem_m - step_m) <= 0.15:
                step_m = d_rem_m
                v_new = 0.0
        else:
            v_cand = min(config.V_MAX, lift.velocity + config.ACCEL * dt)
            step_cand = 0.5 * (lift.velocity + v_cand) * dt
            brake_cand = kinematics.braking_distance_m(v_cand)
            if step_cand + brake_cand <= d_rem_m + 1e-6:
                v_new = v_cand
                step_m = step_cand
            elif lift.velocity * dt + d_brake_m <= d_rem_m + 1e-6 and lift.velocity > 1e-4:
                v_new = lift.velocity
                step_m = min(d_rem_m, lift.velocity * dt)
            elif lift.velocity > 1e-4:
                v_new = max(0.0, lift.velocity - config.ACCEL * dt)
                step_m = min(d_rem_m, 0.5 * (lift.velocity + v_new) * dt)
            else:
                v_new = 0.0
                step_m = min(d_rem_m, max(0.05, 0.5 * config.ACCEL * dt * dt))

        sign = 1.0 if target_floor >= lift.position else -1.0
        lift.position += sign * (step_m / config.FLOOR_HEIGHT_M)
        lift.position = max(float(config.MIN_FLOOR), min(float(config.MAX_FLOOR), lift.position))
        lift.velocity = v_new

        if abs(target_floor - lift.position) * config.FLOOR_HEIGHT_M <= 0.05 and lift.velocity <= config.ACCEL * dt + 1e-4:
            lift.position = float(target_floor)
            lift.velocity = 0.0
            return True
        return False

    def _advance_out_of_service(self, lift: Lift, dt: float) -> None:
        """If fault occurs mid-trip, stop at the next reachable floor and release passengers."""
        at_floor = abs(lift.position - round(lift.position)) <= 1e-3
        if at_floor and lift.velocity <= 1e-3:
            lift.position = float(round(lift.position))
            lift.velocity = 0.0
            lift.direction = "idle"
            lift.passengers = 0
            return

        d_brake = kinematics.braking_distance_floors(lift.velocity)
        if lift.direction == "up":
            target = min(config.MAX_FLOOR, math.ceil(lift.position + d_brake - 1e-6))
        elif lift.direction == "down":
            target = max(config.MIN_FLOOR, math.floor(lift.position - d_brake + 1e-6))
        else:
            target = round(lift.position)

        arrived = self._move_toward_floor_nonstop(lift, float(target), dt, allow_wrong_way_brake=False)
        if arrived:
            lift.direction = "idle"
            lift.passengers = 0

    def _advance_fire_recall(self, lift: Lift, dt: float) -> None:
        """Recall lift non-stop to recall floor; reverse at nearest floor without opening doors."""
        recall_floor = (
            self.fire_recall_floor if self.fire_recall_floor is not None else config.FIRE_RECALL_FLOOR
        )

        # If lift was moving away from recall_floor, stop at nearest reachable floor first (doors closed).
        turnaround = self._fire_turnaround_floor.get(lift.id)
        if turnaround is not None:
            arrived_turn = self._move_toward_floor_nonstop(
                lift, float(turnaround), dt, allow_wrong_way_brake=False
            )
            if arrived_turn:
                self._fire_turnaround_floor[lift.id] = None
                lift.direction = "up" if recall_floor > lift.position else "down"
            return

        arrived = self._move_toward_floor_nonstop(
            lift, float(recall_floor), dt, allow_wrong_way_brake=True
        )
        if arrived:
            lift.direction = "idle"
            lift.passengers = 0
            lift.door_remaining_s = 1.0  # Keep doors open while parked in fire recall

    def _advance_emergency_lift(self, lift: Lift, dt: float) -> None:
        case_id = self._emergency_by_lift.get(lift.id)
        case = self._find_emergency_case(case_id) if case_id is not None else None
        if case is None or case.phase in ("completed", "cancelled"):
            self._emergency_by_lift.pop(lift.id, None)
            lift.state = "operational"
            lift.direction = "idle"
            return

        if case.phase == "dispatched":
            # Finish current door cycle before express dispatch
            if lift.door_remaining_s > 0.0:
                lift.velocity = 0.0
                lift.door_remaining_s = max(0.0, lift.door_remaining_s - dt)
                return
            arrived = self._move_toward_floor_nonstop(lift, float(case.floor), dt)
            if arrived:
                case.phase = "at_pickup"
                lift.direction = "idle"
                if case.clear_car:
                    lift.passengers = 0
                lift.passengers = min(config.CAPACITY_PAX, lift.passengers + 1)
                lift.door_remaining_s = kinematics.stop_time_s(2)
            return

        if case.phase == "at_pickup":
            lift.velocity = 0.0
            lift.door_remaining_s = max(0.0, lift.door_remaining_s - dt)
            if lift.door_remaining_s == 0.0:
                if case.floor == config.FIRE_RECALL_FLOOR:
                    self._complete_emergency(lift, case)
                else:
                    case.phase = "transporting"
                    lift.direction = "down" if config.FIRE_RECALL_FLOOR < lift.position else "up"
            return

        if case.phase == "transporting":
            arrived = self._move_toward_floor_nonstop(lift, float(config.FIRE_RECALL_FLOOR), dt)
            if arrived:
                self._complete_emergency(lift, case)

    def _complete_emergency(self, lift: Lift, case: EmergencyCase) -> None:
        case.phase = "completed"
        self._emergency_by_lift.pop(lift.id, None)
        lift.passengers = 0
        lift.velocity = 0.0
        lift.direction = "idle"
        lift.door_remaining_s = kinematics.stop_time_s(2)
        lift.state = "operational"
        self._dispatch_next_queued_emergency()

    def _advance_lift(self, lift: Lift, dt: float) -> None:
        if lift.state == "out_of_service":
            self._advance_out_of_service(lift, dt)
            return

        if lift.state == "fire_recall":
            self._advance_fire_recall(lift, dt)
            return

        if lift.state == "emergency":
            self._advance_emergency_lift(lift, dt)
            return

        if lift.door_remaining_s > 0.0:
            lift.velocity = 0.0
            lift.door_remaining_s = max(0.0, lift.door_remaining_s - dt)
            if lift.door_remaining_s == 0.0 and not lift.stops:
                lift.direction = "idle"
            return

        if not lift.stops:
            lift.velocity = 0.0
            lift.direction = "idle"
            if self.background_traffic and lift.state == "operational" and not self.fire_active:
                if self._idle_cooldown[lift.id] > 0.0:
                    self._idle_cooldown[lift.id] = max(0.0, self._idle_cooldown[lift.id] - dt)
                else:
                    self._enqueue_background_trip(lift)
            return

        timeline, _ = route_planner.simulate_stops(lift, lift.stops)
        if not timeline:
            lift.velocity = 0.0
            lift.direction = "idle"
            return

        next_step = timeline[0]
        arrived = self._move_toward_floor_nonstop(lift, float(next_step.floor), dt)
        if arrived:
            self._serve_floor_stops(lift, next_step.floor, next_step.direction, next_step.stops_served)

    def _serve_floor_stops(
        self,
        lift: Lift,
        floor: int,
        post_direction: str,
        stops_served: list[Stop],
    ) -> None:
        lift.position = float(floor)
        lift.velocity = 0.0

        served_ids = {id(s) for s in stops_served}
        actual_served = [s for s in lift.stops if id(s) in served_ids]
        if not actual_served:
            actual_served = [s for s in lift.stops if s.floor == floor]

        # Process drops before pickups so alighting passengers free capacity first
        actual_served.sort(key=lambda st: 0 if st.type == "drop" else 1)

        pax_changing = 0
        for s in actual_served:
            if s.type == "drop":
                pax_changing += s.pax
                lift.passengers = max(0, lift.passengers - s.pax)
            else:
                boarded = (lift.passengers + s.pax) <= config.CAPACITY_PAX
                if boarded:
                    pax_changing += s.pax
                    lift.passengers += s.pax
                    if s.dest_floor is not None and s.dest_floor != floor:
                        lift.stops.append(
                            Stop(
                                floor=s.dest_floor,
                                type="drop",
                                pax=s.pax,
                                user_id=s.user_id,
                                is_background=s.is_background,
                            )
                        )
                if self.track_events:
                    self.pickup_events.append(
                        {
                            "lift_id": lift.id,
                            "floor": floor,
                            "call_dir": s.call_dir,
                            "dest_floor": s.dest_floor,
                            "user_id": s.user_id,
                            "reservation_id": s.reservation_id,
                            "time": self.sim_time,
                            "boarded": boarded,
                        }
                    )
                if s.reservation_id:
                    self.dispatcher.reservations.pop(s.reservation_id, None)

        lift.stops = [s for s in lift.stops if s not in actual_served]
        lift.door_remaining_s = kinematics.stop_time_s(pax_changing)
        lift.direction = post_direction if lift.stops else "idle"

    # --- Emergency & Fire Helpers ---

    def _find_emergency_case(self, case_id: Optional[int]) -> Optional[EmergencyCase]:
        if case_id is None:
            return None
        return next((c for c in self.emergency_cases if c.id == case_id), None)

    def _active_emergency_count(self) -> int:
        return sum(
            1 for c in self.emergency_cases
            if c.phase in ("dispatched", "at_pickup", "transporting")
        )

    def _dispatch_emergency_case(self, case: EmergencyCase) -> bool:
        """Assign an operational lift to `case`, returning True if dispatched."""
        if self.fire_active or self._active_emergency_count() >= config.EMERG_MAX_CONCURRENT:
            return False

        chosen_lift, express_eta, clear_car = select_emergency_lift(self.lifts, case.floor)
        if chosen_lift is None:
            return False

        # Reassign non-emergency user pickups/reservations on chosen_lift to other operational lifts
        reassigned = self.dispatcher.redispatch_lift_reservations(self.lifts, chosen_lift.id)
        onboard_delayed, onboard_delay_s = estimate_emergency_delay(
            chosen_lift, case.floor, express_eta
        )

        # Skip all remaining intermediate stops on chosen_lift
        chosen_lift.stops = []
        chosen_lift.state = "emergency"

        case.chosen_lift = chosen_lift.id
        case.phase = "dispatched"
        case.clear_car = clear_car
        case.passengers_delayed = onboard_delayed + len(reassigned)
        case.total_delay_s = onboard_delay_s + len(reassigned) * (express_eta + 10.0)
        self._emergency_by_lift[chosen_lift.id] = case.id
        return True

    def _dispatch_next_queued_emergency(self) -> None:
        while (
            self.emergency_queue
            and not self.fire_active
            and self._active_emergency_count() < config.EMERG_MAX_CONCURRENT
        ):
            next_id = self.emergency_queue[0]
            case = self._find_emergency_case(next_id)
            if case is None or case.phase != "queued":
                self.emergency_queue.pop(0)
                continue
            if self._dispatch_emergency_case(case):
                self.emergency_queue.pop(0)
            else:
                break

    # --- Public API operations ---

    def get_state(self) -> dict:
        with self.lock:
            active_emerg = [
                c.to_dict() for c in self.emergency_cases
                if c.phase in ("dispatched", "at_pickup", "transporting", "queued")
            ]
            return {
                "sim_time": round(self.sim_time, 2),
                "sim_speed": self.sim_speed,
                "traffic_mode": self.traffic_mode,
                "fire_active": self.fire_active,
                "fire_floor": self.fire_floor,
                "fire_recall_floor": self.fire_recall_floor,
                "active_reservations": len(self.dispatcher.reservations),
                "active_emergencies": self._active_emergency_count(),
                "queued_emergencies": len(self.emergency_queue),
                "emergencies": active_emerg,
                "lifts": [lift.to_dict() for lift in self.lifts],
            }

    def recommend(
        self,
        floor: object,
        direction: object,
        destination: object = None,
        user_id: str = "anonymous",
    ) -> dict:
        with self.lock:
            return self.dispatcher.recommend(
                self.lifts,
                floor=floor,
                direction=direction,
                destination=destination,
                user_id=user_id,
                fire_active=self.fire_active,
                create_reservation=True,
            )

    def trigger_medical_emergency(self, payload: dict) -> dict:
        """Handle POST /emergency/medical under lock."""
        if not isinstance(payload, dict):
            raise EmergencyRejectedError("Request body must be a JSON object.", 400, "invalid_request")

        user_id = payload.get("user_id")
        if not isinstance(user_id, str) or not user_id.strip():
            raise EmergencyRejectedError("Missing required 'user_id'.", 400, "missing_user_id")
        user_id = user_id.strip()

        if payload.get("confirm") is not True:
            raise EmergencyRejectedError(
                "Medical emergency requires explicit confirm: true.", 400, "confirm_required"
            )

        reason = payload.get("reason")
        if reason not in VALID_EMERGENCY_REASONS:
            raise EmergencyRejectedError(
                f"reason must be one of {VALID_EMERGENCY_REASONS}.", 400, "invalid_reason"
            )

        floor = payload.get("floor")
        if not isinstance(floor, int) or isinstance(floor, bool) or not (
            config.MIN_FLOOR <= floor <= config.MAX_FLOOR
        ):
            raise EmergencyRejectedError(
                f"floor must be an integer between {config.MIN_FLOOR} and {config.MAX_FLOOR}.",
                400,
                "invalid_floor",
            )

        with self.lock:
            if self.fire_active:
                raise EmergencyRejectedError(
                    "Fire recall is active. Emergency requests are rejected until fire mode is reset.",
                    409,
                    "fire_active",
                )

            strikes = self.user_strikes.get(user_id, 0)
            if strikes >= config.EMERG_STRIKES_LIMIT:
                raise EmergencyRejectedError(
                    f"User '{user_id}' has {strikes} false-alarm strikes (limit {config.EMERG_STRIKES_LIMIT}); admin approval required.",
                    403,
                    "strikes_exceeded",
                )

            last_ts = self.user_last_emergency.get(user_id)
            if last_ts is not None and (self.sim_time - last_ts) < config.EMERG_COOLDOWN_S:
                remaining = round(config.EMERG_COOLDOWN_S - (self.sim_time - last_ts), 1)
                raise EmergencyRejectedError(
                    f"Cooldown active for '{user_id}'. Try again in {remaining}s.",
                    429,
                    "cooldown",
                )

            self.user_last_emergency[user_id] = self.sim_time
            case = EmergencyCase(
                id=self._next_emergency_id,
                user_id=user_id,
                floor=floor,
                reason=reason,
                timestamp=self.sim_time,
            )
            self._next_emergency_id += 1
            self.emergency_cases.append(case)

            dispatched = self._dispatch_emergency_case(case)
            if not dispatched:
                case.phase = "queued"
                self.emergency_queue.append(case.id)

            res = case.to_dict()
            res["status"] = "dispatched" if dispatched else "queued"
            res["queue_position"] = (
                self.emergency_queue.index(case.id) + 1 if not dispatched else None
            )
            res["message"] = (
                f"Emergency lift {case.chosen_lift} dispatched express to floor {floor}."
                if dispatched
                else f"Maximum concurrent emergencies ({config.EMERG_MAX_CONCURRENT}) active; queued at position {res['queue_position']}."
            )
            if case.clear_car:
                res["clear_car_message"] = "EMERGENCY: Please clear the car immediately."
            return res

    def trigger_fire(self, user_id: str = "anonymous", fire_floor: Optional[int] = None) -> dict:
        """Handle POST /fire/trigger (Phase 1 recall; FIRE > MEDICAL > NORMAL)."""
        if fire_floor is not None:
            if not isinstance(fire_floor, int) or isinstance(fire_floor, bool) or not (
                config.MIN_FLOOR <= fire_floor <= config.MAX_FLOOR
            ):
                raise ValidationError(
                    f"fire floor must be an integer between {config.MIN_FLOOR} and {config.MAX_FLOOR}."
                )

        clean_user = user_id.strip() if isinstance(user_id, str) and user_id.strip() else "anonymous"
        with self.lock:
            recall_floor = (
                config.FIRE_ALT_FLOOR
                if fire_floor == config.FIRE_RECALL_FLOOR
                else config.FIRE_RECALL_FLOOR
            )
            self.fire_active = True
            self.fire_floor = fire_floor
            self.fire_recall_floor = recall_floor

            entry = {
                "user_id": clean_user,
                "timestamp": round(self.sim_time, 2),
                "fire_floor": fire_floor,
                "recall_floor": recall_floor,
            }
            self.fire_log.append(entry)

            # Cancel all active and queued medical emergencies
            for case in self.emergency_cases:
                if case.phase in ("queued", "dispatched", "at_pickup", "transporting"):
                    case.phase = "cancelled"
            self.emergency_queue.clear()
            self._emergency_by_lift.clear()

            # Cancel all hall calls and reservations
            self.dispatcher.reservations.clear()

            for lift in self.lifts:
                lift.stops = []
                if lift.state != "out_of_service":
                    lift.state = "fire_recall"
                    lift.door_remaining_s = 0.0
                    # If moving away from recall_floor, stop at nearest reachable floor first without opening doors
                    moving_away = (
                        lift.velocity > 1e-4
                        and (
                            (lift.direction == "up" and recall_floor < lift.position - 1e-4)
                            or (lift.direction == "down" and recall_floor > lift.position + 1e-4)
                        )
                    )
                    if moving_away:
                        d_brake = kinematics.braking_distance_floors(lift.velocity)
                        if lift.direction == "up":
                            turn_f = min(config.MAX_FLOOR, math.ceil(lift.position + d_brake - 1e-6))
                        else:
                            turn_f = max(config.MIN_FLOOR, math.floor(lift.position - d_brake + 1e-6))
                        self._fire_turnaround_floor[lift.id] = turn_f
                    else:
                        self._fire_turnaround_floor[lift.id] = None

            return {
                "fire_active": True,
                "fire_floor": fire_floor,
                "recall_floor": recall_floor,
                "triggered_by": clean_user,
                "timestamp": entry["timestamp"],
                "message": f"Fire recall activated: all operational lifts recalling non-stop to floor {recall_floor}.",
            }

    def reset_fire(self, admin_user: str = "admin") -> dict:
        """Admin-only reset of Phase 1 fire recall."""
        with self.lock:
            self.fire_active = False
            self.fire_floor = None
            self.fire_recall_floor = None
            self._fire_turnaround_floor.clear()
            for lift in self.lifts:
                if lift.state == "fire_recall":
                    lift.state = "operational"
                    lift.door_remaining_s = 0.0
                    lift.velocity = 0.0
                    lift.direction = "idle"
            return {
                "fire_active": False,
                "reset_by": admin_user,
                "lifts": [l.to_dict() for l in self.lifts],
            }

    def get_emergency_log(self) -> dict:
        """Admin view of all emergency cases, user strikes, and fire log."""
        with self.lock:
            return {
                "emergencies": [c.to_dict() for c in self.emergency_cases],
                "user_strikes": dict(self.user_strikes),
                "fire_log": list(self.fire_log),
            }

    def set_emergency_verdict(self, case_id: int, verdict: str) -> dict:
        """Admin marks an emergency case as 'verified' or 'false_alarm'."""
        normalized = verdict.strip().lower().replace(" ", "_") if isinstance(verdict, str) else ""
        if normalized not in VALID_VERDICTS:
            raise ValidationError(f"verdict must be one of {VALID_VERDICTS}.")

        with self.lock:
            case = self._find_emergency_case(case_id)
            if case is None:
                raise KeyError(f"Emergency case {case_id} not found.")

            prev_verdict = case.verdict
            case.verdict = normalized
            if normalized == "false_alarm" and prev_verdict != "false_alarm":
                self.user_strikes[case.user_id] = self.user_strikes.get(case.user_id, 0) + 1
            elif normalized == "verified" and prev_verdict == "false_alarm":
                self.user_strikes[case.user_id] = max(0, self.user_strikes.get(case.user_id, 0) - 1)

            return {
                "case": case.to_dict(),
                "user_strikes": self.user_strikes.get(case.user_id, 0),
            }

    def set_speed(self, speed: object) -> dict:
        if not isinstance(speed, int) or isinstance(speed, bool) or speed not in config.SIM_SPEED_OPTIONS:
            raise ValidationError(f"speed must be one of {config.SIM_SPEED_OPTIONS}.")
        with self.lock:
            self.sim_speed = speed
            return {"sim_speed": self.sim_speed}

    def set_mode(self, mode: object) -> dict:
        if mode not in VALID_TRAFFIC_MODES:
            raise ValidationError(f"mode must be one of {VALID_TRAFFIC_MODES}.")
        with self.lock:
            self.traffic_mode = mode
            return {"traffic_mode": self.traffic_mode}

    def set_state(self, payload: dict) -> dict:
        """Apply manual state overrides to a lift while keeping the model consistent."""
        if not isinstance(payload, dict):
            raise ValidationError("Request body must be a JSON object.")
        lift_id = payload.get("id")
        if not isinstance(lift_id, int) or isinstance(lift_id, bool):
            raise ValidationError("Lift 'id' must be an integer (1-4).")

        with self.lock:
            lift = next((l for l in self.lifts if l.id == lift_id), None)
            if lift is None:
                raise ValidationError(f"Lift {lift_id} not found (valid IDs: 1-{config.NUM_LIFTS}).")

            old_state = lift.state

            if "state" in payload and payload["state"] is not None:
                new_state = payload["state"]
                if new_state not in VALID_LIFT_STATES:
                    raise ValidationError(f"Invalid state {new_state!r}; expected {VALID_LIFT_STATES}.")
                lift.state = new_state

            if "load" in payload and payload["load"] is not None:
                load_val = payload["load"]
                if not isinstance(load_val, (int, float)) or isinstance(load_val, bool):
                    raise ValidationError("load must be a number between 0.0 and 1.0.")
                if load_val < 0.0 or load_val > 1.5:
                    raise ValidationError("load must be between 0.0 and 1.5.")
                lift.set_load(float(load_val))

            if "passengers" in payload and payload["passengers"] is not None:
                pax = payload["passengers"]
                if not isinstance(pax, int) or isinstance(pax, bool) or pax < 0:
                    raise ValidationError("passengers must be a non-negative integer.")
                lift.passengers = pax

            if "current_floor" in payload and payload["current_floor"] is not None:
                cf = payload["current_floor"]
                if not isinstance(cf, (int, float)) or isinstance(cf, bool):
                    raise ValidationError("current_floor must be a number between 0 and 20.")
                if not (config.MIN_FLOOR <= float(cf) <= config.MAX_FLOOR):
                    raise ValidationError(
                        f"current_floor must be between {config.MIN_FLOOR} and {config.MAX_FLOOR}."
                    )
                lift.position = float(cf)
                lift.velocity = 0.0
                lift.door_remaining_s = 0.0

            if "direction" in payload and payload["direction"] is not None:
                d = payload["direction"]
                if d not in VALID_DIRECTIONS:
                    raise ValidationError(f"direction must be one of {VALID_DIRECTIONS}.")
                lift.direction = d

            if "stops" in payload and payload["stops"] is not None:
                raw_stops = payload["stops"]
                if not isinstance(raw_stops, list):
                    raise ValidationError("stops must be a list.")
                parsed_stops: list[Stop] = []
                for item in raw_stops:
                    if isinstance(item, int) and not isinstance(item, bool):
                        parsed_stops.append(Stop(floor=item, type="drop", pax=1))
                    elif isinstance(item, dict):
                        s_floor = item.get("floor")
                        s_type = item.get("type", "drop")
                        s_pax = item.get("pax", 1)
                        s_dir = item.get("call_dir")
                        if not isinstance(s_floor, int) or isinstance(s_floor, bool):
                            raise ValidationError("Each stop must have an integer 'floor'.")
                        if s_type not in VALID_STOP_TYPES:
                            raise ValidationError(f"Invalid stop type {s_type!r}.")
                        try:
                            parsed_stops.append(
                                Stop(floor=s_floor, type=s_type, pax=int(s_pax), call_dir=s_dir)
                            )
                        except ValueError as exc:
                            raise ValidationError(str(exc)) from exc
                    else:
                        raise ValidationError("Invalid stop entry in stops list.")
                lift.stops = parsed_stops
                kept_res_ids = {s.reservation_id for s in lift.stops if s.reservation_id}
                for res_id, res in list(self.dispatcher.reservations.items()):
                    if res.lift_id == lift.id and res_id not in kept_res_ids:
                        self.dispatcher.reservations.pop(res_id, None)

            self._idle_cooldown[lift.id] = 3.0

            reassignments: list[dict] = []
            if lift.state == "out_of_service":
                lift.door_remaining_s = 0.0
                reassignments = self.dispatcher.redispatch_lift_reservations(self.lifts, lift.id)
                lift.stops = []

                # If an emergency lift faulted, re-dispatch its active emergency immediately
                failed_case_id = self._emergency_by_lift.pop(lift.id, None)
                if failed_case_id is not None:
                    failed_case = self._find_emergency_case(failed_case_id)
                    if failed_case is not None and failed_case.phase in ("dispatched", "at_pickup", "transporting"):
                        failed_case.chosen_lift = None
                        if not self._dispatch_emergency_case(failed_case):
                            failed_case.phase = "queued"
                            self.emergency_queue.insert(0, failed_case.id)

                if abs(lift.position - round(lift.position)) <= 1e-3 and lift.velocity <= 1e-3:
                    lift.position = float(round(lift.position))
                    lift.velocity = 0.0
                    lift.direction = "idle"
                    if old_state != "out_of_service":
                        lift.passengers = 0

            return {
                "lift": lift.to_dict(),
                "reassignments": reassignments,
            }
