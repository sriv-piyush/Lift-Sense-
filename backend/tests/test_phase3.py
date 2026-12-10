"""Phase 3 tests: simulation engine, physics stepping, background traffic, and Flask API."""

import time

from backend import config
from backend.app import create_app
from backend.simulation import SimulationEngine


def _make_test_client(background_traffic: bool = False):
    engine = SimulationEngine(auto_start=False, background_traffic=background_traffic)
    app = create_app(engine=engine, start_sim=False)
    app.config["TESTING"] = True
    return app.test_client(), engine


class TestSimulationEngine:
    def test_lift_travels_and_serves_reservation_to_destination(self):
        engine = SimulationEngine(auto_start=False, background_traffic=False)
        # Put all lifts at floor 0 except 2-4 out of service so Lift 1 handles the trip
        for lid in (2, 3, 4):
            engine.set_state({"id": lid, "state": "out_of_service"})

        res = engine.recommend(floor=5, direction="up", destination=10, user_id="u1")
        assert res["recommended_lift"] == 1
        assert len(engine.lifts[0].stops) == 1

        # Step simulation up to 40 simulated seconds -> lift picks up at 5 and drops at 10
        picked_up = False
        for _ in range(160):
            engine.step(config.SIM_TICK_S)
            if engine.lifts[0].passengers == 1 and abs(engine.lifts[0].position - 5.0) < 0.05:
                picked_up = True

        assert picked_up
        assert round(engine.lifts[0].position) == 10
        assert engine.lifts[0].passengers == 0
        assert engine.lifts[0].stops == []
        assert len(engine.dispatcher.reservations) == 0

    def test_deterministic_seeded_background_traffic(self):
        e1 = SimulationEngine(auto_start=False, background_traffic=True, seed=42)
        e2 = SimulationEngine(auto_start=False, background_traffic=True, seed=42)

        for _ in range(40):
            e1.step(config.SIM_TICK_S)
            e2.step(config.SIM_TICK_S)

        assert e1.get_state() == e2.get_state()
        # Lifts should have picked up scripted stops and started moving
        assert any(l["position"] != config.IDLE_PARK_FLOORS[l["id"]] or l["stops"] for l in e1.get_state()["lifts"])

    def test_background_thread_ticks_and_stops(self):
        engine = SimulationEngine(auto_start=True, background_traffic=True)
        try:
            time.sleep(0.6)
            state = engine.get_state()
            assert state["sim_time"] > 0.0
        finally:
            engine.stop()


class TestPhase3API:
    def test_get_state_shape(self):
        client, _ = _make_test_client()
        resp = client.get("/state")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["sim_speed"] == 1
        assert data["traffic_mode"] == "interfloor"
        assert len(data["lifts"]) == 4
        for lift in data["lifts"]:
            for key in ("id", "position", "velocity", "direction", "state", "passengers", "load", "stops"):
                assert key in lift

    def test_recommend_endpoint_and_invalid_inputs_400(self):
        client, engine = _make_test_client()

        # Invalid inputs -> 400
        assert client.get("/recommend?floor=21&dir=down").status_code == 400
        assert client.get("/recommend?floor=20&dir=up").status_code == 400
        assert client.get("/recommend?floor=0&dir=down").status_code == 400
        assert client.get("/recommend?dir=up").status_code == 400
        assert client.get("/recommend?floor=5.5&dir=up").status_code == 400

        # Valid call -> 200 and updates lift stops
        resp = client.get("/recommend?floor=5&dir=up&dest=12&user_id=alice")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["status"] == "ok"
        assert data["recommended_lift"] in (1, 2, 3, 4)
        chosen_id = data["recommended_lift"]
        chosen_lift = next(l for l in engine.lifts if l.id == chosen_id)
        assert any(s.floor == 5 and s.type == "pickup" for s in chosen_lift.stops)

    def test_set_state_and_fault_redispatch(self):
        client, engine = _make_test_client()

        # Place Lift 1 at floor 5, Lift 2 at floor 0, others out of service
        assert client.post("/set_state", json={"id": 3, "state": "out_of_service"}).status_code == 200
        assert client.post("/set_state", json={"id": 4, "state": "out_of_service"}).status_code == 200
        resp = client.post(
            "/set_state",
            json={"id": 1, "current_floor": 5, "load": 0.50, "direction": "idle", "stops": []},
        )
        assert resp.status_code == 200
        assert resp.get_json()["lift"]["passengers"] == round(0.50 * 13)

        # Recommend at floor 5 -> Lift 1 chosen
        rec = client.get("/recommend?floor=5&dir=up&user_id=bob").get_json()
        assert rec["recommended_lift"] == 1

        # Fault Lift 1 -> reservation immediately re-dispatched to Lift 2
        fault_resp = client.post("/set_state", json={"id": 1, "state": "out_of_service"})
        assert fault_resp.status_code == 200
        reassignments = fault_resp.get_json()["reassignments"]
        assert len(reassignments) == 1
        assert reassignments[0]["from_lift"] == 1
        assert reassignments[0]["to_lift"] == 2
        assert any(s.floor == 5 for s in engine.lifts[1].stops)

    def test_sim_speed_and_mode_endpoints(self):
        client, _ = _make_test_client()

        for speed in (1, 2, 5):
            r = client.post("/sim/speed", json={"speed": speed})
            assert r.status_code == 200
            assert r.get_json()["sim_speed"] == speed

        assert client.post("/sim/speed", json={"speed": 3}).status_code == 400

        for mode in ("up-peak", "down-peak", "interfloor", "random"):
            r = client.post("/sim/mode", json={"mode": mode})
            assert r.status_code == 200
            assert r.get_json()["traffic_mode"] == mode

        assert client.post("/sim/mode", json={"mode": "turbo"}).status_code == 400
