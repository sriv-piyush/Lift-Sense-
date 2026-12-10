"""Evaluation harness comparing Nearest-Car baseline vs. LiftSense dispatch."""

import argparse
import csv
from dataclasses import dataclass
import math
import random
from typing import Optional

from . import config, kinematics
from .models import Stop
from .simulation import SimulationEngine, VALID_TRAFFIC_MODES


@dataclass
class SimRequest:
    """One synthetic hall-call request in an evaluation workload."""

    req_id: int
    arrival_s: float
    floor: int
    direction: str
    dest_floor: int


def generate_workload(
    mode: str,
    n_requests: int = 500,
    seed: int = config.SIM_SEED,
) -> list[SimRequest]:
    """Generate a deterministic seeded sequence of hall-call requests for `mode`."""
    rng = random.Random(seed + hash(mode) % 10000)
    requests: list[SimRequest] = []
    t = 0.0

    for i in range(n_requests):
        # Mean inter-arrival ~5.0s (~12 calls/min across 4 lifts: realistic peak load)
        t += rng.uniform(3.5, 6.5)

        if mode == "up-peak":
            if rng.random() < 0.80:
                floor = 0
                dest = rng.randint(1, config.MAX_FLOOR)
            else:
                floor = rng.randint(1, config.MAX_FLOOR - 1)
                dest = rng.randint(floor + 1, config.MAX_FLOOR)
        elif mode == "down-peak":
            if rng.random() < 0.80:
                floor = rng.randint(1, config.MAX_FLOOR)
                dest = 0
            else:
                floor = rng.randint(2, config.MAX_FLOOR)
                dest = rng.randint(0, floor - 1)
        elif mode == "interfloor":
            floor = rng.randint(1, config.MAX_FLOOR - 1)
            dest = rng.randint(1, config.MAX_FLOOR - 1)
            while dest == floor:
                dest = rng.randint(1, config.MAX_FLOOR - 1)
        else:  # random
            floor = rng.randint(config.MIN_FLOOR, config.MAX_FLOOR)
            dest = rng.randint(config.MIN_FLOOR, config.MAX_FLOOR)
            while dest == floor:
                dest = rng.randint(config.MIN_FLOOR, config.MAX_FLOOR)

        direction = "up" if dest > floor else "down"
        requests.append(
            SimRequest(
                req_id=i,
                arrival_s=round(t, 2),
                floor=floor,
                direction=direction,
                dest_floor=dest,
            )
        )
    return requests


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def _nearest_car_dispatch(
    engine: SimulationEngine,
    req: SimRequest,
    user_tag: str,
) -> Optional[float]:
    """Assign call to closest operational car by floor distance, ignoring crowd & route."""
    with engine.lock:
        operational = [l for l in engine.lifts if l.state == "operational"]
        if not operational:
            return None
        chosen = min(operational, key=lambda l: (abs(l.position - req.floor), l.id))
        predicted_eta = max(0.0, chosen.door_remaining_s) + kinematics.travel_time_from_state(
            chosen.position, chosen.velocity, chosen.direction, req.floor
        )
        chosen.stops.append(
            Stop(
                floor=req.floor,
                type="pickup",
                pax=1,
                call_dir=req.direction,
                dest_floor=req.dest_floor,
                user_id=user_tag,
            )
        )
        return predicted_eta


def run_single_simulation(
    mode: str,
    algorithm: str,
    workload: list[SimRequest],
    seed: int = config.SIM_SEED,
) -> dict:
    """Run one workload under `algorithm` ('nearest_car' or 'liftsense') and return metrics."""
    engine = SimulationEngine(
        auto_start=False,
        background_traffic=False,
        seed=seed,
        track_events=True,
    )
    engine.traffic_mode = mode

    pending_idx = 0
    n = len(workload)
    retry_queue: list[tuple[SimRequest, int]] = []  # (orig_req, attempt)

    # Active tracking keyed by user_tag -> (orig_arrival_s, dispatch_s, predicted_eta)
    active_calls: dict[str, tuple[float, float, float]] = {}
    wait_times: list[float] = []
    eta_errors: list[float] = []
    failed_boardings = 0

    def submit_call(req: SimRequest, attempt: int) -> None:
        tag = f"eval_{req.req_id}_a{attempt}"
        if algorithm == "nearest_car":
            pred_eta = _nearest_car_dispatch(engine, req, tag)
        else:
            res = engine.recommend(
                floor=req.floor,
                direction=req.direction,
                destination=req.dest_floor,
                user_id=tag,
            )
            pred_eta = res.get("eta")

        if pred_eta is not None:
            active_calls[tag] = (req.arrival_s, engine.sim_time, float(pred_eta))

    # Map req_id -> SimRequest for retries on failed boarding
    req_by_id = {r.req_id: r for r in workload}

    max_drain_s = 1800.0
    last_arrival_s = workload[-1].arrival_s if workload else 0.0
    max_sim_s = last_arrival_s + max_drain_s

    while engine.sim_time <= max_sim_s and (
        pending_idx < n or retry_queue or active_calls
    ):
        # Submit newly arrived requests
        while pending_idx < n and workload[pending_idx].arrival_s <= engine.sim_time + 1e-9:
            submit_call(workload[pending_idx], attempt=0)
            pending_idx += 1

        # Submit retries from failed boardings or expired reservations
        if retry_queue:
            current_retries = list(retry_queue)
            retry_queue.clear()
            for orig_req, attempt in current_retries:
                submit_call(orig_req, attempt=attempt)

        engine.step(config.SIM_TICK_S)

        if engine.pickup_events:
            for ev in engine.pickup_events:
                tag = ev.get("user_id")
                if not tag or tag not in active_calls:
                    continue
                orig_arrival, dispatch_s, pred_eta = active_calls.pop(tag)
                ev_time = ev["time"]
                if ev["boarded"]:
                    wait_times.append(max(0.0, ev_time - orig_arrival))
                    eta_errors.append(abs(pred_eta - max(0.0, ev_time - dispatch_s)))
                else:
                    failed_boardings += 1
                    parts = tag.split("_")
                    req_id = int(parts[1])
                    attempt = int(parts[2][1:])
                    if attempt < 15:
                        retry_queue.append((req_by_id[req_id], attempt + 1))
                    else:
                        wait_times.append(max(0.0, ev_time - orig_arrival))
            engine.pickup_events.clear()

        # If a reservation expired via RESERVATION_TTL_S before pickup, re-enqueue the waiting rider
        if algorithm == "liftsense" and active_calls:
            active_stop_tags = {
                s.user_id
                for lift in engine.lifts
                for s in lift.stops
                if s.type == "pickup" and s.user_id
            }
            expired_tags = [tag for tag in active_calls if tag not in active_stop_tags]
            for tag in expired_tags:
                orig_arrival, _, _ = active_calls.pop(tag)
                parts = tag.split("_")
                req_id = int(parts[1])
                attempt = int(parts[2][1:])
                if attempt < 15:
                    retry_queue.append((req_by_id[req_id], attempt + 1))
                else:
                    wait_times.append(max(0.0, engine.sim_time - orig_arrival))

    sorted_waits = sorted(wait_times)
    avg_wait = sum(sorted_waits) / len(sorted_waits) if sorted_waits else 0.0
    p95_wait = _percentile(sorted_waits, 95.0)
    max_wait = sorted_waits[-1] if sorted_waits else 0.0
    eta_mae = sum(eta_errors) / len(eta_errors) if eta_errors else 0.0

    return {
        "mode": mode,
        "algorithm": algorithm,
        "requests": n,
        "completed": len(wait_times),
        "avg_wait_s": round(avg_wait, 2),
        "p95_wait_s": round(p95_wait, 2),
        "max_wait_s": round(max_wait, 2),
        "failed_boardings": failed_boardings,
        "eta_mae_s": round(eta_mae, 2),
    }


def run_benchmark(
    n_requests: int = 500,
    seed: int = config.SIM_SEED,
    modes: tuple[str, ...] = VALID_TRAFFIC_MODES,
) -> list[dict]:
    """Run Nearest-Car vs. LiftSense across all traffic modes."""
    results: list[dict] = []
    for mode in modes:
        workload = generate_workload(mode, n_requests=n_requests, seed=seed)
        for algo in ("nearest_car", "liftsense"):
            results.append(run_single_simulation(mode, algo, workload, seed=seed))
    return results


def format_table(rows: list[dict]) -> str:
    """Format benchmark rows into an aligned ASCII table."""
    headers = [
        "Mode",
        "Algorithm",
        "Reqs",
        "Avg Wait(s)",
        "P95 Wait(s)",
        "Max Wait(s)",
        "Failed Board",
        "ETA Error(s)",
    ]
    data = [
        [
            r["mode"],
            r["algorithm"],
            str(r["requests"]),
            f"{r['avg_wait_s']:.2f}",
            f"{r['p95_wait_s']:.2f}",
            f"{r['max_wait_s']:.2f}",
            str(r["failed_boardings"]),
            f"{r['eta_mae_s']:.2f}",
        ]
        for r in rows
    ]
    widths = [
        max(len(headers[col]), *(len(row[col]) for row in data))
        for col in range(len(headers))
    ]
    fmt_row = lambda vals: " | ".join(vals[i].ljust(widths[i]) for i in range(len(vals)))
    sep = "-+-".join("-" * w for w in widths)
    lines = [fmt_row(headers), sep]
    for row in data:
        lines.append(fmt_row(row))
    return "\n".join(lines)


def write_csv(rows: list[dict], csv_path: str) -> None:
    """Write benchmark rows to `csv_path`."""
    fieldnames = [
        "mode",
        "algorithm",
        "requests",
        "completed",
        "avg_wait_s",
        "p95_wait_s",
        "max_wait_s",
        "failed_boardings",
        "eta_mae_s",
    ]
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="LiftSense vs Nearest-Car Evaluation Harness")
    parser.add_argument("--requests", type=int, default=500, help="Requests per traffic mode")
    parser.add_argument("--seed", type=int, default=config.SIM_SEED, help="Random seed")
    parser.add_argument(
        "--csv",
        type=str,
        default="evaluation_results.csv",
        help="Path to output CSV file",
    )
    args = parser.parse_args()

    rows = run_benchmark(n_requests=args.requests, seed=args.seed)
    print(format_table(rows))
    if args.csv:
        write_csv(rows, args.csv)
        print(f"\nSaved CSV report to {args.csv}")


if __name__ == "__main__":
    main()
