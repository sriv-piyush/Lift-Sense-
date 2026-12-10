"""Phase 4 tests: medical emergency, fire recall, admin endpoints, and mid-trip faults."""

from backend import config
from backend.app import create_app
from backend.simulation import SimulationEngine


def _make_client():
    engine = SimulationEngine(auto_start=False, background_traffic=False)
    app = create_app(engine=engine, start_sim=False)
    app.config["TESTING"] = True
    return app.test_client(), engine


ADMIN_HEADERS = {"ADMIN_KEY": config.ADMIN_KEY}


class TestMedicalEmergency:
    def test_validation_rejects_missing_user_or_unconfirmed(self):
        client, _ = _make_client()

        # No user_id -> 400
        r1 = client.post("/emergency/medical", json={"floor": 5, "reason": "medical", "confirm": True})
        assert r1.status_code == 400

        # confirm != true -> 400
        r2 = client.post(
            "/emergency/medical",
            json={"user_id": "u1", "floor": 5, "reason": "medical", "confirm": False},
        )
        assert r2.status_code == 400

        # invalid reason -> 400
        r3 = client.post(
            "/emergency/medical",
            json={"user_id": "u1", "floor": 5, "reason": "bored", "confirm": True},
        )
        assert r3.status_code == 400

    def test_cooldown_enforced_and_expires(self):
        client, engine = _make_client()

        r1 = client.post(
            "/emergency/medical",
            json={"user_id": "alice", "floor": 8, "reason": "medical", "confirm": True},
        )
        assert r1.status_code == 200

        # Immediate second request from same user -> rejected (429 cooldown)
        r2 = client.post(
            "/emergency/medical",
            json={"user_id": "alice", "floor": 9, "reason": "injury", "confirm": True},
        )
        assert r2.status_code == 429

        # Advance sim time past EMERG_COOLDOWN_S (120s) -> allowed again
        for _ in range(int((config.EMERG_COOLDOWN_S + 2) / config.SIM_TICK_S)):
            engine.step(config.SIM_TICK_S)

        r3 = client.post(
            "/emergency/medical",
            json={"user_id": "alice", "floor": 10, "reason": "other", "confirm": True},
        )
        assert r3.status_code == 200

    def test_concurrency_cap_queues_third_and_never_hijacks_all_4_lifts(self):
        client, engine = _make_client()

        r1 = client.post(
            "/emergency/medical",
            json={"user_id": "u1", "floor": 12, "reason": "medical", "confirm": True},
        )
        r2 = client.post(
            "/emergency/medical",
            json={"user_id": "u2", "floor": 15, "reason": "injury", "confirm": True},
        )
        r3 = client.post(
            "/emergency/medical",
            json={"user_id": "u3", "floor": 6, "reason": "other", "confirm": True},
        )

        assert r1.status_code == 200
        assert r2.status_code == 200
        assert r3.status_code == 202
        assert r3.get_json()["status"] == "queued"
        assert r3.get_json()["chosen_lift"] is None

        state = client.get("/state").get_json()
        assert state["active_emergencies"] == config.EMERG_MAX_CONCURRENT
        assert state["queued_emergencies"] == 1
        emergency_lifts = [l for l in state["lifts"] if l["state"] == "emergency"]
        assert len(emergency_lifts) == config.EMERG_MAX_CONCURRENT

        # Step until first emergency finishes pickup + drops at floor 0 -> queued case 3 dispatches!
        for _ in range(300):
            engine.step(config.SIM_TICK_S)

        log = client.get("/admin/emergency_log", headers=ADMIN_HEADERS).get_json()
        phases = [c["phase"] for c in log["emergencies"]]
        assert phases[0] == "completed"
        assert phases[1] == "completed"
        assert phases[2] == "completed"

    def test_strike_limit_blocks_after_3_false_alarms(self):
        client, engine = _make_client()

        for idx in range(config.EMERG_STRIKES_LIMIT):
            r = client.post(
                "/emergency/medical",
                json={"user_id": "prankster", "floor": 4, "reason": "other", "confirm": True},
            )
            assert r.status_code == 200
            case_id = r.get_json()["id"]

            # Admin marks as false alarm -> adds strike
            v = client.post(
                f"/admin/emergency/{case_id}/verdict",
                headers=ADMIN_HEADERS,
                json={"verdict": "false_alarm"},
            )
            assert v.status_code == 200
            assert v.get_json()["user_strikes"] == idx + 1

            # Step past emergency completion & cooldown
            for _ in range(int((config.EMERG_COOLDOWN_S + 2) / config.SIM_TICK_S)):
                engine.step(config.SIM_TICK_S)

        # 4th attempt by prankster -> rejected (403 strikes_exceeded)
        r_blocked = client.post(
            "/emergency/medical",
            json={"user_id": "prankster", "floor": 4, "reason": "medical", "confirm": True},
        )
        assert r_blocked.status_code == 403

    def test_load_limit_and_clear_car_fallback_and_pickup_reassignment(self):
        client, engine = _make_client()

        # Put Lift 1 at floor 5 with 80% load (> 70% EMERG_LOAD_LIMIT),
        # Lift 2 at floor 8 with 50% load (<= 70%), Lifts 3 & 4 out of service.
        client.post("/set_state", json={"id": 1, "current_floor": 5, "load": 0.80, "stops": []})
        client.post("/set_state", json={"id": 2, "current_floor": 8, "load": 0.50, "stops": []})
        client.post("/set_state", json={"id": 3, "state": "out_of_service"})
        client.post("/set_state", json={"id": 4, "state": "out_of_service"})

        # Give Lift 2 a normal reservation at floor 12
        rec = client.get("/recommend?floor=12&dir=up&user_id=normal_user").get_json()
        assert rec["recommended_lift"] == 2

        # Emergency at floor 5 -> Lift 2 is eligible (<=70%), Lift 1 is >70%, so Lift 2 wins!
        em = client.post(
            "/emergency/medical",
            json={"user_id": "patient1", "floor": 5, "reason": "medical", "confirm": True},
        ).get_json()
        assert em["chosen_lift"] == 2
        assert em["clear_car"] is False
        # Normal reservation on Lift 2 was reassigned to Lift 1!
        assert any(s.floor == 12 for s in engine.lifts[0].stops)
        assert engine.lifts[1].stops == []

        # Now test clear_car fallback when ALL operational lifts exceed 70% load
        client2, _ = _make_client()
        for lid in range(1, 5):
            client2.post("/set_state", json={"id": lid, "current_floor": lid * 2, "load": 0.85, "stops": []})
        em2 = client2.post(
            "/emergency/medical",
            json={"user_id": "patient2", "floor": 3, "reason": "injury", "confirm": True},
        ).get_json()
        assert em2["chosen_lift"] == 1  # closest to floor 3
        assert em2["clear_car"] is True
        assert "clear the car" in em2["clear_car_message"].lower()


class TestFireModeAndAdmin:
    def test_fire_overrides_medical_recalls_all_to_0_and_requires_admin_reset(self):
        client, engine = _make_client()

        # Create a normal reservation and a medical emergency first
        client.get("/recommend?floor=10&dir=up&user_id=bob")
        em = client.post(
            "/emergency/medical",
            json={"user_id": "med1", "floor": 12, "reason": "medical", "confirm": True},
        )
        assert em.status_code == 200

        # Put Lift 1 mid-flight moving UP away from floor 0 at floor 10
        engine.lifts[0].position = 10.0
        engine.lifts[0].velocity = 2.0
        engine.lifts[0].direction = "up"

        # Single-click fire trigger (no login, no confirmation)
        f_resp = client.post("/fire/trigger", json={"user_id": "reporter"})
        assert f_resp.status_code == 200
        assert f_resp.get_json()["fire_active"] is True
        assert f_resp.get_json()["recall_floor"] == 0

        # Normal and medical requests are rejected while fire mode is active
        assert client.get("/recommend?floor=5&dir=up&user_id=u1").status_code == 409
        assert (
            client.post(
                "/emergency/medical",
                json={"user_id": "u2", "floor": 5, "reason": "medical", "confirm": True},
            ).status_code
            == 409
        )

        # Step simulation until all lifts complete recall to floor 0
        for _ in range(250):
            engine.step(config.SIM_TICK_S)

        state = client.get("/state").get_json()
        for lift in state["lifts"]:
            assert lift["state"] == "fire_recall"
            assert lift["position"] == 0.0
            assert lift["stops"] == []

        # Non-admin cannot reset fire mode
        assert client.post("/fire/reset").status_code == 401
        assert client.post("/fire/reset", headers={"ADMIN_KEY": "wrong"}).status_code == 403

        # Admin reset restores operational state
        reset_resp = client.post("/fire/reset", headers=ADMIN_HEADERS)
        assert reset_resp.status_code == 200
        assert reset_resp.get_json()["fire_active"] is False
        assert client.get("/recommend?floor=5&dir=up&user_id=u1").status_code == 200

    def test_fire_at_floor_0_uses_alternate_floor_1(self):
        client, engine = _make_client()
        f_resp = client.post("/fire/trigger", json={"user_id": "guard", "floor": 0})
        assert f_resp.status_code == 200
        assert f_resp.get_json()["recall_floor"] == 1

        for _ in range(200):
            engine.step(config.SIM_TICK_S)

        for lift in engine.lifts:
            assert lift.position == 1.0

    def test_admin_endpoints_require_admin_key(self):
        client, _ = _make_client()
        assert client.get("/admin/emergency_log").status_code == 401
        assert client.post("/admin/emergency/1/verdict", json={"verdict": "verified"}).status_code == 401
        assert client.get("/admin/emergency_log", headers=ADMIN_HEADERS).status_code == 200


class TestMidTripFaults:
    def test_mid_trip_fault_stops_at_next_floor_releases_pax_and_redispatches(self):
        client, engine = _make_client()
        client.post("/set_state", json={"id": 3, "state": "out_of_service"})
        client.post("/set_state", json={"id": 4, "state": "out_of_service"})

        # Put Lift 2 far away at floor 0 so Lift 1 (at 6.3 moving UP with 2 pax) wins call at floor 10
        client.post("/set_state", json={"id": 2, "current_floor": 0, "stops": []})
        engine.lifts[0].position = 6.3
        engine.lifts[0].velocity = 2.0
        engine.lifts[0].direction = "up"
        engine.lifts[0].passengers = 2

        rec = client.get("/recommend?floor=10&dir=up&user_id=rider").get_json()
        assert rec["recommended_lift"] == 1

        # Trigger out_of_service mid-trip on Lift 1
        fault = client.post("/set_state", json={"id": 1, "state": "out_of_service"})
        assert fault.status_code == 200
        # Reservation immediately re-dispatched to Lift 2
        assert fault.get_json()["reassignments"][0]["to_lift"] == 2

        # Step simulation: Lift 1 stops safely at next reachable floor (>= 7) and releases pax
        for _ in range(40):
            engine.step(config.SIM_TICK_S)

        assert engine.lifts[0].velocity == 0.0
        assert engine.lifts[0].position == round(engine.lifts[0].position)
        assert engine.lifts[0].position >= 7.0
        assert engine.lifts[0].passengers == 0
