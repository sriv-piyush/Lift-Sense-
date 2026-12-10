import React from "react";

const MAX_FLOOR = 20;

function dirSymbol(dir) {
  if (dir === "up") return "\u2191";
  if (dir === "down") return "\u2193";
  return "\u2022";
}

export default function ShaftStrip({ lifts, recommendedLiftId }) {
  const floorMarks = [20, 15, 10, 5, 0];

  return (
    <section className="panel">
      <div className="panel-header">
        <h3>Live Shaft Strip</h3>
        <span className="muted-text">Backend float position (500ms linear sync)</span>
      </div>

      <div className="shaft-strip-container">
        {(!lifts || lifts.length === 0) ? (
          <div className="loading-strip">
            SYNCING SHAFTS <span className="blink-cursor">_</span>
          </div>
        ) : (
          <>
            <div className="shaft-axis">
              {floorMarks.map((f) => (
                <span key={f} className="shaft-axis-label">
                  F{f}
                </span>
              ))}
            </div>

            <div className="shaft-grid">
              {lifts.map((lift) => {
                const pct = Math.max(0, Math.min(100, (lift.position / MAX_FLOOR) * 100));
                const loadPct = Math.round((lift.load || 0) * 100);
                const isWinner = recommendedLiftId === lift.id;
                const stateClass = `car-${lift.state}`;

                return (
                  <div key={lift.id} className={`shaft-column ${isWinner ? "shaft-winner" : ""}`}>
                    <div className="shaft-header">
                      <span>Lift {lift.id}</span>
                      <span className="shaft-pos">{lift.position.toFixed(1)}</span>
                    </div>

                    <div className="shaft-track">
                      <div
                        className={`shaft-car ${stateClass} ${isWinner ? "shaft-car-winner" : ""}`}
                        style={{ bottom: `calc(${pct}% - 14px)` }}
                        title={`Lift ${lift.id} | Floor ${lift.position.toFixed(2)} | ${lift.state}`}
                      >
                        <span className="car-dir">{dirSymbol(lift.direction)}</span>
                        <span className="car-load">{loadPct}%</span>
                      </div>
                    </div>

                    <div className="shaft-footer">
                      <span className={`state-tag state-${lift.state}`}>
                        {lift.state.replace(/_/g, " ")}
                      </span>
                      <span className="muted-text">{lift.stops ? lift.stops.length : 0} stops</span>
                    </div>
                  </div>
                );
              })}
            </div>
          </>
        )}
      </div>
    </section>
  );
}
