import React from "react";

function dirArrow(dir) {
  if (dir === "up") return "UP";
  if (dir === "down") return "DOWN";
  return "IDLE";
}

export default function HeroCard({ recommendation, fireActive, fireRecallFloor }) {
  if (fireActive) {
    return (
      <section className="hero-card">
        <div className="hero-content">
          <div className="hero-eyebrow">PHASE 1 FIRE RECALL</div>
          <h2 className="hero-title hero-title-compact">SERVICE SUSPENDED</h2>
          <p className="hero-eta">
            RECALLING NON-STOP TO FLOOR {fireRecallFloor ?? 0}
          </p>
          <p className="hero-reason">
            Normal and medical dispatch are locked until an administrator resets fire mode.
          </p>
        </div>
      </section>
    );
  }

  if (!recommendation) {
    return (
      <section className="hero-card">
        <div className="hero-content">
          <div className="hero-eyebrow">DISPATCH ADVISOR</div>
          <h2 className="hero-title hero-title-compact">READY FOR CALL</h2>
          <p className="hero-eta">SELECT FLOOR AND DIRECTION BELOW</p>
          <p className="hero-reason">
            LiftSense balances arrival ETA, crowding penalties, ride time, and onboard disruption.
          </p>
        </div>
      </section>
    );
  }

  const {
    status,
    recommended_lift: liftId,
    eta,
    stops_count: stopsCount,
    load_now: loadNow,
    load_at_arrival: loadAtArrival,
    direction,
    reason,
    message,
  } = recommendation;

  if (status === "no_service" || liftId === null || liftId === undefined) {
    return (
      <section className="hero-card">
        <div className="hero-content">
          <div className="hero-eyebrow">NO SERVICE</div>
          <h2 className="hero-title hero-title-compact">NO LIFTS</h2>
          <p className="hero-eta">{(message || "All lifts are currently unavailable.").toUpperCase()}</p>
          <p className="hero-reason">{reason}</p>
        </div>
      </section>
    );
  }

  const etaRounded = eta !== null && eta !== undefined ? Math.round(eta) : "--";
  const loadNowPct = loadNow !== null && loadNow !== undefined ? Math.round(loadNow * 100) : 0;
  const loadArrPct =
    loadAtArrival !== null && loadAtArrival !== undefined ? Math.round(loadAtArrival * 100) : 0;

  return (
    <section className="hero-card">
      <div className="hero-content">
        <div className="hero-top-row">
          <span className="hero-eyebrow">
            {status === "crowded" ? "CROWDED FALLBACK" : "RECOMMENDED LIFT"}
          </span>
          {recommendation.duplicate && <span className="hero-pill">ACTIVE RESERVATION</span>}
        </div>

        <h2 className="hero-title">LIFT {liftId}</h2>
        <p className="hero-eta">ARRIVING IN {etaRounded}s</p>

        <div className="hero-stats-row">
          <div className="hero-stat-cell">
            <span className="hero-stat-label">STOPS</span>
            <span className="hero-stat-value">{stopsCount ?? 0}</span>
          </div>
          <div className="hero-stat-cell">
            <span className="hero-stat-label">LOAD NOW &rarr; ARRIVAL</span>
            <span className="hero-stat-value">
              {loadNowPct}% &rarr; {loadArrPct}%
            </span>
          </div>
          <div className="hero-stat-cell">
            <span className="hero-stat-label">DIRECTION</span>
            <span className="hero-stat-value">{dirArrow(direction)}</span>
          </div>
        </div>

        <p className="hero-reason">{reason}</p>
      </div>
    </section>
  );
}
