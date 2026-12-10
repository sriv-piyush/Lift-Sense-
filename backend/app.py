"""Flask REST API for LiftSense."""

import os
from typing import Optional

from flask import Flask, jsonify, request
from flask_cors import CORS

from . import config
from .dispatcher import ValidationError
from .simulation import EmergencyRejectedError, SimulationEngine


def _parse_int_param(raw: Optional[str], name: str, required: bool = False) -> Optional[int]:
    if raw is None or raw == "":
        if required:
            raise ValidationError(f"Missing required query parameter '{name}'.")
        return None
    try:
        if "." in raw:
            raise ValueError()
        return int(raw)
    except ValueError as exc:
        raise ValidationError(f"Parameter '{name}' must be an integer.") from exc


def _check_admin_header():
    expected = os.environ.get("ADMIN_KEY", config.ADMIN_KEY)
    provided = request.headers.get("ADMIN_KEY")
    if not provided:
        return jsonify({"error": "Missing ADMIN_KEY header."}), 401
    if provided != expected:
        return jsonify({"error": "Invalid ADMIN_KEY."}), 403
    return None


def create_app(
    engine: Optional[SimulationEngine] = None,
    start_sim: bool = True,
) -> Flask:
    """Create and configure the LiftSense Flask application."""
    app = Flask(__name__)
    CORS(app)

    sim_engine = engine or SimulationEngine(auto_start=start_sim)
    app.config["ENGINE"] = sim_engine

    @app.get("/health")
    def health():
        return jsonify({"ok": True}), 200

    @app.get("/state")
    def get_state():
        return jsonify(sim_engine.get_state()), 200

    @app.get("/recommend")
    def recommend():
        try:
            floor = _parse_int_param(request.args.get("floor"), "floor", required=True)
            direction = request.args.get("dir") or request.args.get("direction")
            dest_raw = request.args.get("dest")
            if dest_raw is None:
                dest_raw = request.args.get("destination")
            dest = _parse_int_param(dest_raw, "dest", required=False)
            user_id = (request.args.get("user_id") or "anonymous").strip() or "anonymous"

            result = sim_engine.recommend(
                floor=floor,
                direction=direction,
                destination=dest,
                user_id=user_id,
            )
        except ValidationError as exc:
            return jsonify({"error": str(exc)}), 400

        if result.get("status") == "fire_active":
            return jsonify(result), 409
        return jsonify(result), 200

    @app.post("/set_state")
    def set_state():
        payload = request.get_json(silent=True)
        if payload is None:
            return jsonify({"error": "Invalid or missing JSON body."}), 400
        try:
            res = sim_engine.set_state(payload)
        except ValidationError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(res), 200

    @app.post("/sim/speed")
    def set_sim_speed():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or "speed" not in payload:
            return jsonify({"error": "JSON body must contain 'speed' (1, 2, or 5)."}), 400
        try:
            res = sim_engine.set_speed(payload["speed"])
        except ValidationError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(res), 200

    @app.post("/sim/mode")
    def set_sim_mode():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or "mode" not in payload:
            return jsonify(
                {"error": "JSON body must contain 'mode' (up-peak, down-peak, interfloor, random)."}
            ), 400
        try:
            res = sim_engine.set_mode(payload["mode"])
        except ValidationError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(res), 200

    @app.post("/emergency/medical")
    def emergency_medical():
        payload = request.get_json(silent=True)
        if payload is None:
            return jsonify({"error": "Invalid or missing JSON body."}), 400
        try:
            res = sim_engine.trigger_medical_emergency(payload)
        except EmergencyRejectedError as exc:
            return jsonify({"error": exc.message, "code": exc.code}), exc.status_code
        status_code = 202 if res.get("status") == "queued" else 200
        return jsonify(res), status_code

    @app.post("/fire/trigger")
    def fire_trigger():
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict):
            return jsonify({"error": "JSON body must be an object when provided."}), 400
        user_id = payload.get("user_id", "anonymous")
        fire_floor = payload.get("floor")
        try:
            res = sim_engine.trigger_fire(user_id=user_id, fire_floor=fire_floor)
        except ValidationError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(res), 200

    @app.post("/fire/reset")
    def fire_reset():
        auth_err = _check_admin_header()
        if auth_err is not None:
            return auth_err
        payload = request.get_json(silent=True) or {}
        admin_user = payload.get("user_id", "admin") if isinstance(payload, dict) else "admin"
        return jsonify(sim_engine.reset_fire(admin_user=admin_user)), 200

    @app.get("/admin/emergency_log")
    def admin_emergency_log():
        auth_err = _check_admin_header()
        if auth_err is not None:
            return auth_err
        return jsonify(sim_engine.get_emergency_log()), 200

    @app.post("/admin/emergency/<int:case_id>/verdict")
    def admin_emergency_verdict(case_id: int):
        auth_err = _check_admin_header()
        if auth_err is not None:
            return auth_err
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or "verdict" not in payload:
            return jsonify({"error": "JSON body must contain 'verdict' ('verified' or 'false_alarm')."}), 400
        try:
            res = sim_engine.set_emergency_verdict(case_id, payload["verdict"])
        except ValidationError as exc:
            return jsonify({"error": str(exc)}), 400
        except KeyError as exc:
            return jsonify({"error": str(exc)}), 404
        return jsonify(res), 200

    return app


app = create_app(start_sim=True)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False, use_reloader=False)
