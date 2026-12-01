"""Phase 1 unit tests: config, domain model, kinematics, and route planner."""

import math
import pytest

from backend import config, kinematics, route_planner
from backend.models import Lift, Stop


class TestConfigAndModels:
    def test_config_values_present(self):
        assert config.MIN_FLOOR == 0
        assert config.MAX_FLOOR == 20
        assert config.NUM_LIFTS == 4
        assert config.CAPACITY_PAX == 13
        assert config.FLOOR_HEIGHT_M == 3.0
        assert config.V_MAX == 2.5
        assert config.ACCEL == 1.0

    def test_lift_load_and_set_load(self):
        lift = Lift(id=1)
        assert lift.load == 0.0
        lift.set_load(0.50)
        assert lift.passengers == round(0.50 * 13)  # 6
        assert math.isclose(lift.load, 6 / 13)

        lift.set_load(0.85)
        assert lift.passengers == round(0.85 * 13)  # 11
        assert math.isclose(lift.load, 11 / 13)

    def test_stop_validation(self):
        with pytest.raises(ValueError):
            Stop(floor=21, type="pickup", call_dir="up")
        with pytest.raises(ValueError):
            Stop(floor=5, type="pickup", call_dir=None)
        with pytest.raises(ValueError):
            Stop(floor=5, type="invalid")


class TestKinematics:
    def test_short_hop_never_reaches_vmax_long_trip_does(self):
        # 1 floor = 3.0 m. d_acc = 2.5^2 / 2 = 3.125 m, 2*d_acc = 6.25 m.
        one_floor_m = 1 * config.FLOOR_HEIGHT_M
        assert not kinematics.reaches_cruise_speed(one_floor_m)
        t_one = kinematics.travel_time_m(one_floor_m)
        assert math.isclose(t_one, 2.0 * math.sqrt(3.0 / 1.0), rel_tol=1e-6)

        # 5 floors = 15.0 m >= 6.25 m -> reaches cruise speed V_MAX.
        five_floors_m = 5 * config.FLOOR_HEIGHT_M
        assert kinematics.reaches_cruise_speed(five_floors_m)
        expected_five = (2.0 * 2.5 / 1.0) + (15.0 - 6.25) / 2.5
        assert math.isclose(kinematics.travel_time_m(five_floors_m), expected_five, rel_tol=1e-6)

    def test_stop_time_formula(self):
        # DOOR_OPEN=2 + DOOR_CLOSE=2 + DWELL_BASE=3 + DWELL_PER_PAX=0.8 * pax
        assert math.isclose(kinematics.stop_time_s(0), 7.0)
        assert math.isclose(kinematics.stop_time_s(1), 7.8)
        assert math.isclose(kinematics.stop_time_s(5), 11.0)

    def test_braking_distance_rule(self):
        # At V_MAX = 2.5 m/s, ACCEL = 1.0 m/s^2 -> d_brake = 3.125 m = 1.0417 floors
        d_brake_m = kinematics.braking_distance_m(2.5)
        assert math.isclose(d_brake_m, 3.125)

        # Moving UP at floor 7.43 with v=2.5 -> floor 8 is only 0.57 floors (1.71m) ahead < 3.125m
        assert not kinematics.can_stop_at_floor(7.43, 2.5, "up", 8)
        # Floor 9 is 1.57 floors (4.71m) ahead >= 3.125m -> can stop
        assert kinematics.can_stop_at_floor(7.43, 2.5, "up", 9)

        # Moving DOWN at floor 7.43 with v=2.5 -> floor 7 is 0.43 floors ahead -> cannot stop
        assert not kinematics.can_stop_at_floor(7.43, 2.5, "down", 7)
        # Floor 6 is 1.43 floors (4.29m) ahead -> can stop
        assert kinematics.can_stop_at_floor(7.43, 2.5, "down", 6)


class TestRoutePlanner:
    def test_opposite_direction_has_larger_eta_than_on_the_way(self):
        # Call at floor 8 going UP.
        # Lift 1 at floor 4 moving UP with drop at 12 (on the way!).
        lift_on_way = Lift(
            id=1,
            position=4.0,
            velocity=0.0,
            direction="up",
            passengers=2,
            stops=[Stop(floor=12, type="drop", pax=2)],
        )
        # Lift 2 at floor 4 moving DOWN with drop at 0 (same distance 4 floors, opposite dir!).
        #Wait: let's test Lift 2 at floor 12 moving UP to 16 (or at floor 4 moving UP with drop at 12,
        # vs Lift 2 at floor 4 moving UP with drop at 12 and call is DOWN at 8).
        lift_same_dir_call = Lift(
            id=1,
            position=4.0,
            velocity=0.0,
            direction="up",
            passengers=2,
            stops=[Stop(floor=12, type="drop", pax=2)],
        )
        # Both lifts at floor 4 moving UP with drop at 12; call at floor 8:
        # "up" call is served on the way (4 -> 8 -> 12),
        # "down" call waits until after turnaround at 12 (4 -> 12 -> 8).
        eval_on_way = route_planner.evaluate_call(lift_same_dir_call, call_floor=8, call_dir="up")
        eval_opposite = route_planner.evaluate_call(lift_same_dir_call, call_floor=8, call_dir="down")
        assert eval_opposite.eta > eval_on_way.eta

        # Also compare two lifts at equal distance (4 floors away) from floor 8 UP call:
        # Lift A at 4 going UP (drop at 12) vs Lift B at 12 going UP (drop at 16).
        lift_b = Lift(
            id=2,
            position=12.0,
            velocity=0.0,
            direction="up",
            passengers=2,
            stops=[Stop(floor=16, type="drop", pax=2)],
        )
        eval_a = route_planner.evaluate_call(lift_on_way, call_floor=8, call_dir="up")
        eval_b = route_planner.evaluate_call(lift_b, call_floor=8, call_dir="up")
        assert eval_b.eta > eval_a.eta

    def test_turnaround_pickup_is_served(self):
        # Lift at 5 moving UP with only a DOWN call at 10 -> turns around at 10 and picks up.
        lift = Lift(id=1, position=5.0, velocity=0.0, direction="up", passengers=0, stops=[])
        ev = route_planner.evaluate_call(lift, call_floor=10, call_dir="down")
        assert math.isclose(ev.eta, kinematics.travel_time_floors(5), rel_tol=1e-6)
        assert ev.stops_before == 0

    def test_braking_distance_skips_too_close_floor_on_first_pass(self):
        # Lift at 7.43 moving UP at 2.5 m/s with drop at 12.
        # Call at floor 8 UP cannot be caught on the UP pass; must sweep up to 12 then come back.
        lift = Lift(
            id=1,
            position=7.43,
            velocity=2.5,
            direction="up",
            passengers=1,
            stops=[Stop(floor=12, type="drop", pax=1)],
        )
        ev = route_planner.evaluate_call(lift, call_floor=8, call_dir="up")
        assert ev.stops_before == 1  # serves floor 12 first
        assert ev.ordered_stops[0].floor == 12
        assert ev.ordered_stops[1].floor == 8

    def test_load_at_arrival_and_stops_counts(self):
        # Lift at 0 moving UP with 8 pax: drops 3 at floor 4, picks up 1 at floor 6.
        # New call at floor 8 UP, with another drop at floor 12 and floor 15.
        lift = Lift(
            id=1,
            position=0.0,
            velocity=0.0,
            direction="up",
            passengers=8,
            stops=[
                Stop(floor=4, type="drop", pax=3),
                Stop(floor=6, type="pickup", pax=1, call_dir="up"),
                Stop(floor=12, type="drop", pax=2),
                Stop(floor=15, type="drop", pax=3),
            ],
        )
        ev = route_planner.evaluate_call(lift, call_floor=8, call_dir="up")
        assert ev.stops_before == 2  # floors 4 and 6
        assert ev.stops_after == 2   # floors 12 and 15
        assert ev.passengers_at_arrival == 6  # 8 - 3 + 1
        assert math.isclose(ev.load_at_arrival, 6 / 13)
        assert ev.ride_time is None
        assert ev.ride_extra > 0.0

    def test_destination_gives_real_ride_time_and_disruption(self):
        lift = Lift(
            id=1,
            position=0.0,
            velocity=0.0,
            direction="up",
            passengers=4,
            stops=[Stop(floor=12, type="drop", pax=4)],
        )
        ev = route_planner.evaluate_call(lift, call_floor=5, call_dir="up", dest_floor=10)
        assert ev.ride_time is not None
        assert math.isclose(ev.ride_time, kinematics.travel_time_floors(5), rel_tol=1e-6)
        assert ev.ride_extra == 0.0
        # Adding pickup at 5 and drop at 10 delays the 4 onboard pax going to 12!
        assert ev.disruption > 0.0

    def test_destination_not_visited_before_pickup(self):
        # Lift at 6 moving UP with drop at 10; caller at 5 UP wants dest 8.
        # Must NOT drop at 8 before picking up at 5!
        lift = Lift(
            id=1,
            position=6.0,
            velocity=0.0,
            direction="up",
            passengers=1,
            stops=[Stop(floor=10, type="drop", pax=1)],
        )
        ev = route_planner.evaluate_call(lift, call_floor=5, call_dir="up", dest_floor=8)
        floors = [s.floor for s in ev.ordered_stops]
        assert floors.index(5) < floors.index(8)
        assert floors == [10, 5, 8]
