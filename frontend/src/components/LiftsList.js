import React from "react";

export default function LiftsList({ recommendation, liveLifts }) {
  const scoredLifts = recommendation?.lifts;

  const rows =
    scoredLifts && scoredLifts.length > 0
      ? scoredLifts
      : (liveLifts || []).map((l) => ({
          lift_id: l.id,
          eta: null,
          load_now: l.load,
          load_at_arrival: null,
          load_pen: null,
          stops_count: l.stops ? l.stops.length : 0,
          direction: l.direction,
          lift_state: l.state,
          status: l.state === "operational" ? "ready" : "excluded",
          exclusion_reason: l.state !== "operational" ? `state is ${l.state}` : null,
        }));

  const winnerId = recommendation?.recommended_lift ?? null;

  return (
    <section className="panel">
      <div className="panel-header">
        <h3>All Lifts Evaluation</h3>
        <span className="muted-text">
          {scoredLifts ? "Live cost & crowd breakdown" : "Submit a request to score lifts"}
        </span>
      </div>

      <div className="lifts-table-wrap">
        <table className="lifts-table">
          <thead>
            <tr>
              <th>Lift</th>
              <th>ETA</th>
              <th>Stops</th>
              <th>Load (Now &rarr; Arrival)</th>
              <th>Crowd Penalty</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((lift) => {
              const isWinner = winnerId === lift.lift_id;
              const isExcluded = lift.status === "excluded";
              const nowPct = Math.round((lift.load_now ?? 0) * 100);
              const arrPct =
                lift.load_at_arrival !== null && lift.load_at_arrival !== undefined
                  ? `${Math.round(lift.load_at_arrival * 100)}%`
                  : "--";
              const penText =
                lift.load_pen !== null && lift.load_pen !== undefined
                  ? `+${Math.round(lift.load_pen)}s`
                  : "--";

              return (
                <tr
                  key={lift.lift_id}
                  className={[
                    isWinner ? "lift-row-winner" : "",
                    isExcluded ? "lift-row-excluded" : "",
                  ]
                    .filter(Boolean)
                    .join(" ")}
                >
                  <td>
                    <span className="lift-name">Lift {lift.lift_id}</span>
                    {isWinner && <span className="badge">CHOSEN</span>}
                  </td>
                  <td>{lift.eta !== null && lift.eta !== undefined ? `${lift.eta.toFixed(1)}s` : "--"}</td>
                  <td>{lift.stops_count ?? 0}</td>
                  <td>
                    {nowPct}% &rarr; {arrPct}
                  </td>
                  <td>{penText}</td>
                  <td>
                    <span className="status-tag">
                      {(lift.status || "").toUpperCase()}
                    </span>
                    {isExcluded && lift.exclusion_reason && (
                      <span className="exclusion-reason">({lift.exclusion_reason})</span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
