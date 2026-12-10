"""Phase 2 unit tests: normal dispatch, scoring, reservations, aging, and hysteresis."""

import math
import pytest

from backend import config
from backend.dispatcher import Dispatcher, ValidationError, compute_soft_load_penalty
from backend.models import Lift, Stop


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> float:
        self.t += seconds
        return self.t


class TestInputValidation:
    def test_invalid_inputs_raise_validation_error(self):
        d = Dispatcher()
        lifts = [Lift(id=i) for i in range(1, 5)]

        with pytest.raises(ValidationError):
            d.recommend(lifts, floor=21, direction="down", user_id="u1")

        with pytest.raises(ValidationError):
            d.recommend(lifts, floor=-1, direction="up", user_id="u1")

        with pytest.raises(ValidationError):
            d.recommend(lifts, floor=20, direction="up", user_id="u1")

        with pytest.raises(ValidationError):
            d.recommend(lifts, floor=0, direction="down", user_id="u1")

        with pytest.raises(ValidationError):
            d.recommend(lifts, floor=5, direction="sideways", user_id="u1")

        with pytest.raises(ValidationError):
            d.recommend(lifts, floor=5.5, direction="up", user_id="u1")

    def test_fire_mode_rejects_with_clear_message(self):
        d = Dispatcher()
        lifts = [Lift(id=i) for i in range(1, 5)]
        res = d.recommend(lifts, floor=5, direction="up", user_id="u1", fire_active=True)
        assert res["status"] == "fire_active"
        assert res["recommended_lift"] is None
        assert "fire" in res["message"].lower()


class TestNormalDispatchScoring:
    def test_at_floor_90_percent_excluded_alternate_eta_210s_40_percent_chosen(self):
        # Lift 1 is at user's floor 5 with 90% load -> excluded (>= 85%).
        # Lift 2 is far away / busy so ETA ~210s @ 40% load -> still chosen.
        lift1 = Lift(id=1, position=5.0, direction="idle")
        lift1.set_load(0.90)  # round(0.9 * 13) = 12 (92.3%)

        # Build stops on Lift 2 to yield ~210s ETA at 40% load:
        # 20 floors + multiple long sweeps/stops.
        lift2 = Lift(
            id=2,
            position=20.0,
            direction="up",
            stops=[
                Stop(floor=20, type="drop", pax=0),
                Stop(floor=0, type="pickup", pax=0, call_dir="down"),
                Stop(floor=20, type="pickup", pax=0, call_dir="up"),
                Stop(floor=0, type="pickup", pax=0, call_dir="down"),
                Stop(floor=20, type="pickup", pax=0, call_dir="up"),
                Stop(floor=0, type="pickup", pax=0, call_dir="down"),
                Stop(floor=20, type="pickup", pax=0, call_dir="up"),
            ],
        )
        lift2.set_load(0.40)

        # Put lifts 3 and 4 out of service so only 1 vs 2 compete cleanly
        lift3 = Lift(id=3, state="out_of_service")
        lift4 = Lift(id=4, state="out_of_service")

        d = Dispatcher()
        res = d.recommend([lift1, lift2, lift3, lift4], floor=5, direction="up", user_id="u1")

        assert res["status"] == "ok"
        assert res["recommended_lift"] == 2
        lift1_score = next(s for s in res["lifts"] if s["lift_id"] == 1)
        assert lift1_score["status"] == "excluded"
        assert "limit" in lift1_score["exclusion_reason"]

    def test_eta_10s_80_pct_vs_eta_40s_30_pct_picks_30_pct(self):
        # Travel time for 8.33 floors (~25m) is ~12.5s; 5 floors is 8.5s; 6 floors is 9.7s (~10s).
        # Let's position Lift 1 so ETA ~= 10s @ 80% load, Lift 2 so ETA ~= 40s @ 30% load.
        # 6 floors = 18m -> travel_time = 2*2.5/1 + (18-6.25)/2.5 = 5 + 4.7 = 9.7s (~10s)
        lift1 = Lift(id=1, position=0.0, direction="idle")
        lift1.set_load(0.80)  # 10/13 = 76.9% -> load_pen ~ 35.5s -> total ~ 45.2s

        # Lift 2 at 12 moving UP to drop at 20 then down to 6 (~38.4s ETA)
        lift2 = Lift(
            id=2,
            position=12.0,
            direction="up",
            stops=[Stop(floor=20, type="drop", pax=0)],
        )
        lift2.set_load(0.30)  # 4/13 = 30.8% -> load_pen = 0s

        # Verify actual ETAs are near 10s and ~40s
        d = Dispatcher()
        res = d.recommend(
            [lift1, lift2, Lift(id=3, state="out_of_service"), Lift(id=4, state="out_of_service")],
            floor=6,
            direction="up",
            user_id="u1",
        )
        s1 = next(s for s in res["lifts"] if s["lift_id"] == 1)
        s2 = next(s for s in res["lifts"] if s["lift_id"] == 2)
        assert 9.0 <= s1["eta"] <= 11.0
        assert 36.0 <= s2["eta"] <= 42.0
        assert res["recommended_lift"] == 2

    def test_eta_10s_70_pct_vs_eta_40s_30_pct_picks_10s(self):
        lift1 = Lift(id=1, position=0.0, direction="idle")
        lift1.set_load(0.70)  # 9/13 = 69.2% -> load_pen ~ 18.1s -> total ~ 27.8s

        lift2 = Lift(
            id=2,
            position=12.0,
            direction="up",
            stops=[Stop(floor=20, type="drop", pax=0)],
        )
        lift2.set_load(0.30)  # ~38.4s ETA, load_pen = 0

        d = Dispatcher()
        res = d.recommend(
            [lift1, lift2, Lift(id=3, state="out_of_service"), Lift(id=4, state="out_of_service")],
            floor=6,
            direction="up",
            user_id="u1",
        )
        assert res["recommended_lift"] == 1

    def test_both_under_50_percent_lower_eta_wins(self):
        lift1 = Lift(id=1, position=0.0, direction="idle")
        lift1.set_load(0.45)  # 6/13 <= 50% -> load_pen = 0
        lift2 = Lift(id=2, position=4.0, direction="idle")
        lift2.set_load(0.10)  # 1/13 <= 50% -> load_pen = 0

        d = Dispatcher()
        res = d.recommend(
            [lift1, lift2, Lift(id=3, state="out_of_service"), Lift(id=4, state="out_of_service")],
            floor=6,
            direction="up",
            user_id="u1",
        )
        assert res["recommended_lift"] == 2  # closer (2 floors vs 6 floors)

    def test_all_lifts_over_85_percent_returns_crowded_fallback(self):
        lifts = []
        for i in range(1, 5):
            lift = Lift(id=i, position=float(i * 2), direction="idle")
            lift.set_load(0.90 if i != 3 else 0.85)  # Lift 3 is 11/13 = 84.6%... wait!
            lifts.append(lift)
        # Note: round(0.85 * 13) = 11 -> 11/13 = 0.84615 < 0.85!
        # To make all >= 0.85, use passengers=12 (92.3%) and 13 (100%).
        lifts[0].passengers = 13
        lifts[1].passengers = 13
        lifts[2].passengers = 12  # 12/13 = 92.3% (least crowded!)
        lifts[3].passengers = 13

        d = Dispatcher()
        res = d.recommend(lifts, floor=5, direction="up", user_id="u1")
        assert res["status"] == "crowded"
        assert res["recommended_lift"] == 3
        assert res["recheck_in_s"] == config.STARVATION_RECHECK_S

    def test_all_lifts_out_of_service_returns_no_service(self):
        lifts = [Lift(id=i, state="out_of_service") for i in range(1, 5)]
        d = Dispatcher()
        res = d.recommend(lifts, floor=5, direction="up", user_id="u1")
        assert res is not None
        assert res["status"] == "no_service"
        assert res["recommended_lift"] is None
        assert "no service" in res["message"].lower()

    def test_explainability_fields_and_reason_sentence(self):
        lift1 = Lift(id=1, position=5.0, direction="idle")
        lift1.set_load(0.80)  # faster but heavy crowd penalty
        lift2 = Lift(id=2, position=2.0, direction="idle")
        lift2.set_load(0.20)
        lifts = [lift1, lift2, Lift(id=3, state="out_of_service"), Lift(id=4, state="out_of_service")]

        d = Dispatcher()
        res = d.recommend(lifts, floor=5, direction="up", user_id="u1")
        assert res["recommended_lift"] == 2
        assert "Lift 2 chosen" in res["reason"]
        assert "Lift 1" in res["reason"]
        assert len(res["lifts"]) == 4
        for entry in res["lifts"]:
            for key in (
                "lift_id", "eta", "load_now", "load_at_arrival", "load_pen",
                "ride_penalty", "disruption", "total_cost", "status", "exclusion_reason",
            ):
                assert key in entry


class TestReservationsAgingAndHysteresis:
    def test_two_requests_same_floor_get_different_lifts_when_comparable(self):
        # Two empty idle lifts equidistant from floor 5
        lift1 = Lift(id=1, position=0.0, direction="idle")
        lift2 = Lift(id=2, position=10.0, direction="idle")
        lifts = [lift1, lift2, Lift(id=3, state="out_of_service"), Lift(id=4, state="out_of_service")]

        d = Dispatcher()
        res1 = d.recommend(lifts, floor=5, direction="up", user_id="alice")
        res2 = d.recommend(lifts, floor=5, direction="up", user_id="bob")

        assert res1["recommended_lift"] == 1
        assert res2["recommended_lift"] == 2
        assert res1["recommended_lift"] != res2["recommended_lift"]

    def test_duplicate_request_within_10s_returns_same_assignment(self):
        clock = FakeClock(100.0)
        lifts = [Lift(id=1, position=0.0), Lift(id=2, position=0.0)]
        d = Dispatcher(clock=clock)

        r1 = d.recommend(lifts, floor=5, direction="up", user_id="alice")
        clock.advance(5.0)
        r2 = d.recommend(lifts, floor=5, direction="up", user_id="alice")

        assert r1["recommended_lift"] == r2["recommended_lift"]
        assert r2["duplicate"] is True
        assert len(d.reservations) == 1
        assert len(lifts[0].stops) == 1

    def test_hysteresis_blocks_small_gain_and_commit_lock(self):
        clock = FakeClock(0.0)
        lift1 = Lift(id=1, position=0.0, direction="idle")
        lift2 = Lift(id=2, position=1.0, direction="idle")
        lifts = [lift1, lift2]

        d = Dispatcher(clock=clock)
        # Call at floor 10 UP -> Lift 2 is closer (9 floors vs 10 floors -> 1.2s faster -> Lift 2 chosen).
        # Wait: let's have Lift 1 chosen first (say both at 0.0 -> Lift 1 chosen).
        lift2.position = 0.0
        r = d.recommend(lifts, floor=10, direction="up", user_id="alice")
        assert r["recommended_lift"] == 1

        # Move Lift 2 slightly closer (2.0 -> 8 floors away vs 10 floors away -> diff ~2.4s < HYST_MARGIN_S=5s)
        clock.advance(1.0)
        lift2.position = 2.0
        events = d.reevaluate_reservations(lifts)
        assert events == []
        assert d.reservations[r["reservation_id"]].lift_id == 1

        # Now move Lift 2 much closer (position 7.0 -> 3 floors away -> ~6.1s vs ~14.5s, diff ~8.4s > max(5, 1.45))
        # while Lift 1 is still > COMMIT_LOCK_S (5s) from floor 10!
        clock.advance(1.0)
        lift2.position = 7.0
        events = d.reevaluate_reservations(lifts)
        assert len(events) == 1
        assert events[0]["from_lift"] == 1
        assert events[0]["to_lift"] == 2
        assert any(s.reservation_id == r["reservation_id"] for s in lift2.stops)
        assert not any(s.reservation_id == r["reservation_id"] for s in lift1.stops)

        # Now test COMMIT_LOCK_S: make Lift 2 almost at floor 10 (ETA ~3.5s <= 5s) but crowded (80%),
        # while Lift 1 becomes empty and 5 floors away (~8.5s). Even though Lift 1 has much lower cost,
        # Lift 2 is within COMMIT_LOCK_S of arriving, so it MUST NOT reassign!
        clock.advance(1.0)
        lift2.position = 9.0  # 1 floor = 3.46s <= COMMIT_LOCK_S=5s
        lift2.set_load(0.80)
        lift1.position = 5.0
        lift1.passengers = 0
        events = d.reevaluate_reservations(lifts)
        assert events == []
        assert d.reservations[r["reservation_id"]].lift_id == 2

    def test_aging_relaxes_and_forces_load_penalty(self):
        base_pen = compute_soft_load_penalty(0.80, wait_s=0.0)
        relaxed_pen = compute_soft_load_penalty(0.80, wait_s=config.AGING_RELAX_S + 1)
        forced_pen = compute_soft_load_penalty(0.80, wait_s=config.AGING_FORCE_S + 1)

        assert base_pen > 0.0
        assert math.isclose(relaxed_pen, base_pen * 0.5)
        assert forced_pen == 0.0

    def test_reservation_ttl_expires_after_90s(self):
        clock = FakeClock(0.0)
        lifts = [Lift(id=1, position=0.0), Lift(id=2, position=10.0)]
        d = Dispatcher(clock=clock)
        d.recommend(lifts, floor=5, direction="up", user_id="alice")
        assert len(d.reservations) == 1
        assert len(lifts[0].stops) == 1

        clock.advance(config.RESERVATION_TTL_S + 1.0)
        d.reevaluate_reservations(lifts)
        assert len(d.reservations) == 0
        assert len(lifts[0].stops) == 0
