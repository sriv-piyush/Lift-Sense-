"""Normal dispatch, cost scoring, reservations, aging, and hysteresis."""

from dataclasses import dataclass, field
import time
from typing import Callable, Optional
import uuid

from . import config, route_planner
from .models import Lift, Stop, VALID_CALL_DIRECTIONS


class ValidationError(ValueError):
    """Raised when dispatch input parameters are invalid (maps to HTTP 400)."""


@dataclass
class Reservation:
    """Tracks an active hall-call reservation assigned to a lift."""

    id: str
    floor: int
    direction: str
    user_id: str
    lift_id: int
    created_at: float
    dest_floor: Optional[int] = None
    is_crowded: bool = False
    last_crowded_check: float = 0.0


@dataclass
class LiftCandidateScore:
    """Per-lift evaluation record returned for explainability."""

    lift_id: int
    eta: Optional[float]
    load_now: float
    load_at_arrival: Optional[float]
    load_pen: Optional[float]
    ride_penalty: Optional[float]
    disruption: Optional[float]
    total_cost: Optional[float]
    stops_before: Optional[int]
    stops_after: Optional[int]
    stops_count: int
    direction: str
    lift_state: str
    status: str  # "eligible" | "excluded" | "crowded"
    exclusion_reason: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "lift_id": self.lift_id,
            "eta": round(self.eta, 2) if self.eta is not None else None,
            "load_now": round(self.load_now, 4),
            "load_at_arrival": round(self.load_at_arrival, 4) if self.load_at_arrival is not None else None,
            "load_pen": round(self.load_pen, 2) if self.load_pen is not None else None,
            "ride_penalty": round(self.ride_penalty, 2) if self.ride_penalty is not None else None,
            "disruption": round(self.disruption, 2) if self.disruption is not None else None,
            "total_cost": round(self.total_cost, 2) if self.total_cost is not None else None,
            "stops_before": self.stops_before,
            "stops_after": self.stops_after,
            "stops_count": self.stops_count,
            "direction": self.direction,
            "lift_state": self.lift_state,
            "status": self.status,
            "exclusion_reason": self.exclusion_reason,
        }


def validate_call_inputs(
    floor: object,
    direction: object,
    destination: object = None,
) -> tuple[int, str, Optional[int]]:
    """Validate hall call inputs and raise ValidationError on invalid values."""
    if not isinstance(floor, int) or isinstance(floor, bool):
        raise ValidationError(f"floor must be an integer between {config.MIN_FLOOR} and {config.MAX_FLOOR}.")
    if not (config.MIN_FLOOR <= floor <= config.MAX_FLOOR):
        raise ValidationError(f"floor {floor} is out of range ({config.MIN_FLOOR}-{config.MAX_FLOOR}).")

    if direction not in VALID_CALL_DIRECTIONS:
        raise ValidationError("direction must be 'up' or 'down'.")

    if floor == config.MAX_FLOOR and direction == "up":
        raise ValidationError(f"Cannot request 'up' from top floor {config.MAX_FLOOR}.")
    if floor == config.MIN_FLOOR and direction == "down":
        raise ValidationError(f"Cannot request 'down' from ground floor {config.MIN_FLOOR}.")

    dest_int: Optional[int] = None
    if destination is not None and destination != "":
        if not isinstance(destination, int) or isinstance(destination, bool):
            raise ValidationError(
                f"destination must be an integer between {config.MIN_FLOOR} and {config.MAX_FLOOR}."
            )
        if not (config.MIN_FLOOR <= destination <= config.MAX_FLOOR):
            raise ValidationError(
                f"destination {destination} is out of range ({config.MIN_FLOOR}-{config.MAX_FLOOR})."
            )
        dest_int = destination

    return floor, direction, dest_int


def compute_soft_load_penalty(load_fraction: float, wait_s: float = 0.0) -> float:
    """Quadratic soft crowd penalty over (SOFT_LOAD_START, HARD_LOAD_LIMIT] with aging."""
    if wait_s > config.AGING_FORCE_S:
        return 0.0
    if load_fraction <= config.SOFT_LOAD_START:
        pen = 0.0
    else:
        span = config.HARD_LOAD_LIMIT - config.SOFT_LOAD_START
        ratio = (load_fraction - config.SOFT_LOAD_START) / span
        pen = config.LOAD_PEN_MAX_S * (ratio * ratio)
    if wait_s > config.AGING_RELAX_S:
        pen *= 0.5
    return pen


def compute_starvation_load_penalty(load_fraction: float) -> float:
    """Linear crowd penalty used when all operational lifts exceed HARD_LOAD_LIMIT."""
    l_capped = min(max(load_fraction, config.HARD_LOAD_LIMIT), 1.0)
    denom = max(1e-6, 1.0 - config.HARD_LOAD_LIMIT)
    return config.STARVATION_PEN_BASE_S + config.STARVATION_PEN_SLOPE_S * (
        (l_capped - config.HARD_LOAD_LIMIT) / denom
    )


def _evaluate_lift_for_call(
    lift: Lift,
    floor: int,
    direction: str,
    dest_floor: Optional[int],
    wait_s: float,
) -> tuple[LiftCandidateScore, Optional[route_planner.RouteEvaluation]]:
    """Run Stage 1 eligibility + Stage 2 cost scoring for a single lift."""
    if lift.state != "operational":
        return (
            LiftCandidateScore(
                lift_id=lift.id,
                eta=None,
                load_now=lift.load,
                load_at_arrival=None,
                load_pen=None,
                ride_penalty=None,
                disruption=None,
                total_cost=None,
                stops_before=None,
                stops_after=None,
                stops_count=len(lift.stops),
                direction=lift.direction,
                lift_state=lift.state,
                status="excluded",
                exclusion_reason=f"state is {lift.state}",
            ),
            None,
        )

    ev = route_planner.evaluate_call(
        lift,
        call_floor=floor,
        call_dir=direction,
        call_pax=1,
        dest_floor=dest_floor,
    )
    ride_pen = config.W_RIDE * ev.effective_ride_s
    disruption_pen = config.W_SYS * ev.disruption

    if ev.load_at_arrival >= config.HARD_LOAD_LIMIT:
        starv_pen = compute_starvation_load_penalty(ev.load_at_arrival)
        pct = round(ev.load_at_arrival * 100)
        limit_pct = round(config.HARD_LOAD_LIMIT * 100)
        return (
            LiftCandidateScore(
                lift_id=lift.id,
                eta=ev.eta,
                load_now=lift.load,
                load_at_arrival=ev.load_at_arrival,
                load_pen=starv_pen,
                ride_penalty=ride_pen,
                disruption=disruption_pen,
                total_cost=ev.eta + ride_pen + starv_pen + disruption_pen,
                stops_before=ev.stops_before,
                stops_after=ev.stops_after,
                stops_count=len(lift.stops),
                direction=lift.direction,
                lift_state=lift.state,
                status="excluded",
                exclusion_reason=f"load on arrival {pct}% >= {limit_pct}% limit",
            ),
            ev,
        )

    load_pen = compute_soft_load_penalty(ev.load_at_arrival, wait_s=wait_s)
    total_cost = ev.eta + ride_pen + load_pen + disruption_pen
    return (
        LiftCandidateScore(
            lift_id=lift.id,
            eta=ev.eta,
            load_now=lift.load,
            load_at_arrival=ev.load_at_arrival,
            load_pen=load_pen,
            ride_penalty=ride_pen,
            disruption=disruption_pen,
            total_cost=total_cost,
            stops_before=ev.stops_before,
            stops_after=ev.stops_after,
            stops_count=len(lift.stops),
            direction=lift.direction,
            lift_state=lift.state,
            status="eligible",
            exclusion_reason=None,
        ),
        ev,
    )


def _pick_winner(candidates: list[LiftCandidateScore]) -> LiftCandidateScore:
    """Pick minimum cost, breaking ties within TIE_EPS_S deterministically."""
    min_cost = min(c.total_cost for c in candidates if c.total_cost is not None)
    tied = [
        c for c in candidates
        if c.total_cost is not None and c.total_cost <= min_cost + config.TIE_EPS_S
    ]
    return min(
        tied,
        key=lambda c: (
            c.load_at_arrival if c.load_at_arrival is not None else 1.0,
            c.stops_count,
            c.lift_id,
        ),
    )


def _build_explanation(
    status: str,
    winner: Optional[LiftCandidateScore],
    scores: list[LiftCandidateScore],
) -> str:
    """Produce a clear, single-sentence human explanation for the dispatch decision."""
    if status == "fire_active":
        return "Fire recall is active. All elevators are locked out of normal service."
    if status == "no_service" or winner is None:
        return "No service: all lifts are currently unavailable."

    winner_eta = winner.eta if winner.eta is not None else 0.0
    winner_pct = round((winner.load_at_arrival or 0.0) * 100)

    if status == "crowded":
        return (
            f"All lifts >= {round(config.HARD_LOAD_LIMIT * 100)}% full; "
            f"Lift {winner.lift_id} chosen as least-crowded option "
            f"(ETA {round(winner_eta)}s, {winner_pct}% load on arrival)."
        )

    # Check if any other lift had a strictly smaller ETA than the winner
    faster_others = [
        s for s in scores
        if s.lift_id != winner.lift_id and s.eta is not None and s.eta + 0.5 < winner_eta
    ]
    if faster_others:
        fastest = min(faster_others, key=lambda s: s.eta if s.eta is not None else 1e9)
        diff_s = round(winner_eta - (fastest.eta or 0.0))
        fast_pct = round((fastest.load_at_arrival or 0.0) * 100)
        if fastest.status == "excluded":
            return (
                f"Lift {winner.lift_id} chosen: Lift {fastest.lift_id} is {diff_s}s faster "
                f"but will be {fast_pct}% full on arrival ({fastest.exclusion_reason})."
            )
        fast_load_pen = round(fastest.load_pen or 0.0)
        if fast_load_pen > 0:
            return (
                f"Lift {winner.lift_id} chosen: Lift {fastest.lift_id} is {diff_s}s faster "
                f"but will be {fast_pct}% full on arrival (+{fast_load_pen}s crowd penalty)."
            )
        other_pen = round((fastest.ride_penalty or 0.0) + (fastest.disruption or 0.0))
        return (
            f"Lift {winner.lift_id} chosen: Lift {fastest.lift_id} is {diff_s}s faster "
            f"but incurs +{other_pen}s ride/disruption cost."
        )

    return (
        f"Lift {winner.lift_id} chosen: best overall ETA at {round(winner_eta)}s "
        f"({winner_pct}% load on arrival)."
    )


class Dispatcher:
    """Stateful normal dispatcher with reservations, duplicate detection, and hysteresis."""

    def __init__(self, clock: Optional[Callable[[], float]] = None) -> None:
        self._clock = clock or time.monotonic
        self.reservations: dict[str, Reservation] = {}

    def now(self) -> float:
        return float(self._clock())

    def _prune_reservations(self, lifts_by_id: dict[int, Lift], now: float) -> None:
        """Remove expired reservations or ones whose stop has already been served."""
        expired_ids: list[str] = []
        for res_id, res in self.reservations.items():
            lift = lifts_by_id.get(res.lift_id)
            if lift is None:
                expired_ids.append(res_id)
                continue
            stop_present = any(s.reservation_id == res_id for s in lift.stops)
            if not stop_present or (now - res.created_at) >= config.RESERVATION_TTL_S:
                expired_ids.append(res_id)
                lift.stops = [s for s in lift.stops if s.reservation_id != res_id]

        for res_id in expired_ids:
            self.reservations.pop(res_id, None)

    def _find_duplicate(
        self,
        floor: int,
        direction: str,
        user_id: str,
        now: float,
    ) -> Optional[Reservation]:
        if not user_id:
            return None
        for res in self.reservations.values():
            if (
                res.floor == floor
                and res.direction == direction
                and res.user_id == user_id
                and (now - res.created_at) <= config.DUPLICATE_WINDOW_S
            ):
                return res
        return None

    def _remove_reservation_stop(self, lift: Lift, reservation_id: str) -> Optional[Stop]:
        removed: Optional[Stop] = None
        kept: list[Stop] = []
        for s in lift.stops:
            if s.reservation_id == reservation_id and removed is None:
                removed = s
            else:
                kept.append(s)
        lift.stops = kept
        return removed

    def _build_response_for_existing(
        self,
        lifts: list[Lift],
        res: Reservation,
        now: float,
        duplicate: bool = True,
    ) -> dict:
        """Build a fresh explainability response for an already-assigned reservation."""
        wait_s = max(0.0, now - res.created_at)
        scores: list[LiftCandidateScore] = []
        for lift in lifts:
            eval_lift = lift.clone()
            if eval_lift.id == res.lift_id:
                self._remove_reservation_stop(eval_lift, res.id)
            score, _ = _evaluate_lift_for_call(
                eval_lift, res.floor, res.direction, res.dest_floor, wait_s
            )
            scores.append(score)

        winner = next((s for s in scores if s.lift_id == res.lift_id), None)
        status = "crowded" if res.is_crowded else "ok"
        if winner and res.is_crowded and winner.lift_state == "operational":
            winner.status = "crowded"

        reason = _build_explanation(status, winner, scores)
        return {
            "status": status,
            "recommended_lift": res.lift_id,
            "eta": round(winner.eta, 2) if winner and winner.eta is not None else None,
            "stops_count": winner.stops_count if winner else None,
            "load_now": round(winner.load_now, 4) if winner else None,
            "load_at_arrival": (
                round(winner.load_at_arrival, 4)
                if winner and winner.load_at_arrival is not None
                else None
            ),
            "direction": winner.direction if winner else None,
            "reason": reason,
            "message": "Crowded fallback: all lifts >= 85% full." if status == "crowded" else "OK",
            "reservation_id": res.id,
            "duplicate": duplicate,
            "recheck_in_s": config.STARVATION_RECHECK_S if status == "crowded" else None,
            "lifts": [s.to_dict() for s in scores],
        }

    def recommend(
        self,
        lifts: list[Lift],
        floor: object,
        direction: object,
        destination: object = None,
        user_id: str = "anonymous",
        fire_active: bool = False,
        create_reservation: bool = True,
    ) -> dict:
        """Evaluate all lifts and recommend the optimal lift for a hall call."""
        call_floor, call_dir, dest_floor = validate_call_inputs(floor, direction, destination)

        now = self.now()
        lifts_by_id = {lift.id: lift for lift in lifts}
        self._prune_reservations(lifts_by_id, now)

        if fire_active:
            scores = [
                LiftCandidateScore(
                    lift_id=lift.id,
                    eta=None,
                    load_now=lift.load,
                    load_at_arrival=None,
                    load_pen=None,
                    ride_penalty=None,
                    disruption=None,
                    total_cost=None,
                    stops_before=None,
                    stops_after=None,
                    stops_count=len(lift.stops),
                    direction=lift.direction,
                    lift_state=lift.state,
                    status="excluded",
                    exclusion_reason="fire recall active",
                )
                for lift in lifts
            ]
            reason = _build_explanation("fire_active", None, scores)
            return {
                "status": "fire_active",
                "recommended_lift": None,
                "eta": None,
                "stops_count": None,
                "load_now": None,
                "load_at_arrival": None,
                "direction": None,
                "reason": reason,
                "message": reason,
                "reservation_id": None,
                "duplicate": False,
                "recheck_in_s": None,
                "lifts": [s.to_dict() for s in scores],
            }

        dup = self._find_duplicate(call_floor, call_dir, user_id, now)
        if dup is not None and dup.lift_id in lifts_by_id and lifts_by_id[dup.lift_id].state == "operational":
            return self._build_response_for_existing(lifts, dup, now, duplicate=True)

        scores = []
        for lift in lifts:
            score, _ = _evaluate_lift_for_call(lift, call_floor, call_dir, dest_floor, wait_s=0.0)
            scores.append(score)

        eligible = [s for s in scores if s.status == "eligible"]
        operational_crowded = [
            s for s in scores if s.lift_state == "operational" and s.total_cost is not None
        ]

        if eligible:
            status = "ok"
            winner = _pick_winner(eligible)
            message = "OK"
        elif operational_crowded:
            status = "crowded"
            for s in operational_crowded:
                s.status = "crowded"
            winner = _pick_winner(operational_crowded)
            message = (
                f"All operational lifts are >= {round(config.HARD_LOAD_LIMIT * 100)}% full; "
                f"re-checking every {int(config.STARVATION_RECHECK_S)}s."
            )
        else:
            reason = _build_explanation("no_service", None, scores)
            return {
                "status": "no_service",
                "recommended_lift": None,
                "eta": None,
                "stops_count": None,
                "load_now": None,
                "load_at_arrival": None,
                "direction": None,
                "reason": reason,
                "message": reason,
                "reservation_id": None,
                "duplicate": False,
                "recheck_in_s": None,
                "lifts": [s.to_dict() for s in scores],
            }

        reservation_id: Optional[str] = None
        if create_reservation:
            reservation_id = uuid.uuid4().hex[:12]
            winning_lift = lifts_by_id[winner.lift_id]
            winning_lift.stops.append(
                Stop(
                    floor=call_floor,
                    type="pickup",
                    pax=1,
                    call_dir=call_dir,
                    reservation_id=reservation_id,
                    user_id=user_id,
                    created_at=now,
                    dest_floor=dest_floor,
                )
            )
            self.reservations[reservation_id] = Reservation(
                id=reservation_id,
                floor=call_floor,
                direction=call_dir,
                user_id=user_id,
                lift_id=winner.lift_id,
                created_at=now,
                dest_floor=dest_floor,
                is_crowded=(status == "crowded"),
                last_crowded_check=now,
            )

        reason = _build_explanation(status, winner, scores)
        return {
            "status": status,
            "recommended_lift": winner.lift_id,
            "eta": round(winner.eta, 2) if winner.eta is not None else None,
            "stops_count": winner.stops_count,
            "load_now": round(winner.load_now, 4),
            "load_at_arrival": (
                round(winner.load_at_arrival, 4) if winner.load_at_arrival is not None else None
            ),
            "direction": winner.direction,
            "reason": reason,
            "message": message,
            "reservation_id": reservation_id,
            "duplicate": False,
            "recheck_in_s": config.STARVATION_RECHECK_S if status == "crowded" else None,
            "lifts": [s.to_dict() for s in scores],
        }

    def reevaluate_reservations(self, lifts: list[Lift], fire_active: bool = False) -> list[dict]:
        """Re-evaluate active reservations oldest-first with aging and hysteresis.

        Returns a list of reassignment event dicts for logging/debugging.
        """
        now = self.now()
        lifts_by_id = {lift.id: lift for lift in lifts}
        self._prune_reservations(lifts_by_id, now)

        if fire_active:
            for res_id, res in list(self.reservations.items()):
                lift = lifts_by_id.get(res.lift_id)
                if lift:
                    self._remove_reservation_stop(lift, res_id)
                self.reservations.pop(res_id, None)
            return []

        reassignments: list[dict] = []
        ordered_reservations = sorted(self.reservations.values(), key=lambda r: r.created_at)

        for res in ordered_reservations:
            current_lift = lifts_by_id.get(res.lift_id)
            if current_lift is None:
                self.reservations.pop(res.id, None)
                continue

            # Throttle crowded re-checks to STARVATION_RECHECK_S unless current lift went down.
            if (
                res.is_crowded
                and current_lift.state == "operational"
                and (now - res.last_crowded_check) < config.STARVATION_RECHECK_S
            ):
                continue
            if res.is_crowded:
                res.last_crowded_check = now

            wait_s = max(0.0, now - res.created_at)

            # Temporarily remove this reservation's stop from current_lift while scoring
            saved_stop = self._remove_reservation_stop(current_lift, res.id)
            if saved_stop is None:
                self.reservations.pop(res.id, None)
                continue

            scores: list[LiftCandidateScore] = []
            for lift in lifts:
                score, _ = _evaluate_lift_for_call(
                    lift, res.floor, res.direction, res.dest_floor, wait_s=wait_s
                )
                scores.append(score)

            eligible = [s for s in scores if s.status == "eligible"]
            operational_crowded = [
                s for s in scores if s.lift_state == "operational" and s.total_cost is not None
            ]

            current_score = next((s for s in scores if s.lift_id == current_lift.id), None)

            if eligible:
                best = _pick_winner(eligible)
                new_is_crowded = False
            elif operational_crowded:
                best = _pick_winner(operational_crowded)
                new_is_crowded = True
            else:
                # No operational lifts left: drop reservation safely
                self.reservations.pop(res.id, None)
                reassignments.append(
                    {"reservation_id": res.id, "from_lift": current_lift.id, "to_lift": None}
                )
                continue

            should_reassign = False
            if current_lift.state != "operational":
                # Fault / emergency / fire on current lift: re-dispatch immediately
                should_reassign = True
            elif best.lift_id != current_lift.id and current_score is not None:
                cur_eta = current_score.eta if current_score.eta is not None else float("inf")
                cur_cost = current_score.total_cost if current_score.total_cost is not None else float("inf")
                best_cost = best.total_cost if best.total_cost is not None else float("inf")

                # If crowded call now finds an uncrowded eligible lift, switch if not commit-locked
                if cur_eta > config.COMMIT_LOCK_S:
                    if res.is_crowded and not new_is_crowded:
                        should_reassign = True
                    elif current_score.status == "excluded" and best.status == "eligible":
                        should_reassign = True
                    else:
                        margin = max(config.HYST_MARGIN_S, config.HYST_PCT * cur_cost)
                        if (cur_cost - best_cost) > margin:
                            should_reassign = True

            if should_reassign and best.lift_id != current_lift.id:
                target_lift = lifts_by_id[best.lift_id]
                target_lift.stops.append(saved_stop)
                old_lift_id = res.lift_id
                res.lift_id = target_lift.id
                res.is_crowded = new_is_crowded
                reassignments.append(
                    {
                        "reservation_id": res.id,
                        "from_lift": old_lift_id,
                        "to_lift": target_lift.id,
                    }
                )
            else:
                # Keep original reservation on current_lift
                current_lift.stops.append(saved_stop)
                res.is_crowded = new_is_crowded if current_lift.state == "operational" else res.is_crowded

        return reassignments

    def redispatch_lift_reservations(self, lifts: list[Lift], failed_lift_id: int) -> list[dict]:
        """Immediately reassign all reservations belonging to a failed/hijacked lift."""
        lifts_by_id = {lift.id: lift for lift in lifts}
        now = self.now()
        events: list[dict] = []

        target_res = [r for r in self.reservations.values() if r.lift_id == failed_lift_id]
        target_res.sort(key=lambda r: r.created_at)

        for res in target_res:
            failed_lift = lifts_by_id.get(failed_lift_id)
            saved_stop = (
                self._remove_reservation_stop(failed_lift, res.id)
                if failed_lift is not None
                else None
            )
            if saved_stop is None:
                saved_stop = Stop(
                    floor=res.floor,
                    type="pickup",
                    pax=1,
                    call_dir=res.direction,
                    reservation_id=res.id,
                    user_id=res.user_id,
                    created_at=res.created_at,
                    dest_floor=res.dest_floor,
                )

            wait_s = max(0.0, now - res.created_at)
            scores = [
                _evaluate_lift_for_call(
                    lift, res.floor, res.direction, res.dest_floor, wait_s=wait_s
                )[0]
                for lift in lifts
                if lift.id != failed_lift_id
            ]
            eligible = [s for s in scores if s.status == "eligible"]
            operational_crowded = [
                s for s in scores if s.lift_state == "operational" and s.total_cost is not None
            ]

            if eligible:
                best = _pick_winner(eligible)
                res.is_crowded = False
            elif operational_crowded:
                best = _pick_winner(operational_crowded)
                res.is_crowded = True
            else:
                self.reservations.pop(res.id, None)
                events.append({"reservation_id": res.id, "from_lift": failed_lift_id, "to_lift": None})
                continue

            target_lift = lifts_by_id[best.lift_id]
            target_lift.stops.append(saved_stop)
            res.lift_id = target_lift.id
            events.append(
                {
                    "reservation_id": res.id,
                    "from_lift": failed_lift_id,
                    "to_lift": target_lift.id,
                }
            )

        return events
