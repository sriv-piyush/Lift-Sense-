import React, { useCallback, useEffect, useState } from "react";
import {
  getEmergencyLog,
  resetFire,
  setEmergencyVerdict,
  setLiftState,
} from "../api";

export default function AdminPanel({ userId, simState, onStateRefresh }) {
  const [adminKeyInput, setAdminKeyInput] = useState("");
  const [adminKey, setAdminKey] = useState("");
  const [logData, setLogData] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(false);

  // Manual override quick controls for testing
  const [overrideLiftId, setOverrideLiftId] = useState(1);
  const [overrideState, setOverrideState] = useState("operational");
  const [overrideLoad, setOverrideLoad] = useState("");

  const loadLog = useCallback(async (keyToUse) => {
    if (!keyToUse) return;
    setLoading(true);
    setError("");
    try {
      const data = await getEmergencyLog(keyToUse);
      setLogData(data);
    } catch (err) {
      setError(err.message);
      if (err.status === 401 || err.status === 403) {
        setAdminKey("");
        setLogData(null);
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (adminKey) {
      loadLog(adminKey);
    }
  }, [adminKey, loadLog]);

  function handleUnlock(e) {
    e.preventDefault();
    const trimmed = adminKeyInput.trim();
    if (!trimmed) {
      setError("Enter the ADMIN_KEY.");
      return;
    }
    setAdminKey(trimmed);
  }

  async function handleVerdict(caseId, verdict) {
    setError("");
    setNotice("");
    try {
      await setEmergencyVerdict({ adminKey, caseId, verdict });
      setNotice(`Case #${caseId} marked as ${verdict.replace("_", " ")}.`);
      await loadLog(adminKey);
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleFireReset() {
    setError("");
    setNotice("");
    try {
      await resetFire({ adminKey, userId });
      setNotice("Fire recall reset. Operational lifts restored.");
      await onStateRefresh();
      await loadLog(adminKey);
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleOverrideSubmit(e) {
    e.preventDefault();
    setError("");
    setNotice("");
    const payload = { id: Number(overrideLiftId), state: overrideState };
    if (overrideLoad !== "") {
      payload.load = Number(overrideLoad) / 100;
    }
    try {
      await setLiftState(payload);
      setNotice(`Updated Lift ${overrideLiftId}.`);
      await onStateRefresh();
    } catch (err) {
      setError(err.message);
    }
  }

  if (!adminKey) {
    return (
      <section className="panel admin-gate">
        <div className="panel-header">
          <h3>Admin Console (Key-Protected)</h3>
        </div>
        <p className="muted-text">
          Enter the server <code>ADMIN_KEY</code> to view emergency logs, issue verdicts, and reset fire recall.
        </p>
        <form className="inline-form" onSubmit={handleUnlock} style={{ marginTop: "14px" }}>
          <input
            type="password"
            className="text-input"
            placeholder="ADMIN_KEY"
            value={adminKeyInput}
            onChange={(e) => setAdminKeyInput(e.target.value)}
          />
          <button type="submit" className="btn btn-primary">
            Unlock Admin
          </button>
        </form>
        {error && <div className="inline-error" style={{ marginTop: "12px" }}>{error}</div>}
      </section>
    );
  }

  const emergencies = logData?.emergencies || [];
  const strikes = logData?.user_strikes || {};
  const fireLog = logData?.fire_log || [];

  return (
    <div className="admin-stack">
      <section className="panel">
        <div className="panel-header">
          <h3>Fire Recall Control</h3>
          <div className="row-actions">
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => loadLog(adminKey)}
              disabled={loading}
            >
              {loading ? (
                <>
                  Syncing <span className="blink-cursor">_</span>
                </>
              ) : (
                "Refresh Log"
              )}
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => {
                setAdminKey("");
                setLogData(null);
              }}
            >
              Lock
            </button>
          </div>
        </div>

        <div className="admin-fire-row">
          <div>
            <strong>STATUS:</strong>{" "}
            {simState?.fire_active ? (
              <span className="text-active-flag">
                ACTIVE (RECALL FLOOR {simState.fire_recall_floor ?? 0})
              </span>
            ) : (
              <span className="muted-text">NORMAL (NO ACTIVE FIRE ALARM)</span>
            )}
          </div>
          <button
            type="button"
            className="btn btn-fire"
            disabled={!simState?.fire_active}
            onClick={handleFireReset}
          >
            Reset Fire Mode
          </button>
        </div>

        {error && <div className="inline-error">{error}</div>}
        {notice && <div className="inline-notice">{notice}</div>}
      </section>

      <section className="panel">
        <div className="panel-header">
          <h3>Medical Emergency Log</h3>
          <span className="muted-text">{emergencies.length} recorded cases</span>
        </div>

        {emergencies.length === 0 ? (
          <p className="muted-text">No medical emergencies logged yet.</p>
        ) : (
          <div className="lifts-table-wrap">
            <table className="lifts-table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>User</th>
                  <th>Floor</th>
                  <th>Reason</th>
                  <th>Time</th>
                  <th>Lift</th>
                  <th>Delayed Pax</th>
                  <th>Delay (s)</th>
                  <th>Verdict</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {emergencies.map((c) => (
                  <tr key={c.id}>
                    <td>#{c.id}</td>
                    <td>
                      {c.user_id}{" "}
                      {(strikes[c.user_id] || 0) > 0 && (
                        <span className="badge">
                          {strikes[c.user_id]} strike{strikes[c.user_id] > 1 ? "s" : ""}
                        </span>
                      )}
                    </td>
                    <td>F{c.floor}</td>
                    <td>{c.reason}</td>
                    <td>{c.timestamp}s</td>
                    <td>{c.chosen_lift ? `Lift ${c.chosen_lift}` : c.phase}</td>
                    <td>{c.passengers_delayed}</td>
                    <td>{c.total_delay_s}s</td>
                    <td>
                      <span className="status-tag">
                        {(c.verdict ? c.verdict.replace("_", " ") : c.phase).toUpperCase()}
                      </span>
                    </td>
                    <td>
                      <div className="row-actions">
                        <button
                          type="button"
                          className="btn btn-small btn-ok"
                          onClick={() => handleVerdict(c.id, "verified")}
                        >
                          Verified
                        </button>
                        <button
                          type="button"
                          className="btn btn-small btn-danger"
                          onClick={() => handleVerdict(c.id, "false_alarm")}
                        >
                          False Alarm
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="panel">
        <div className="panel-header">
          <h3>Lift State Override (Testing / Faults)</h3>
          <span className="muted-text">Calls POST /set_state</span>
        </div>
        <form className="inline-form" onSubmit={handleOverrideSubmit}>
          <select
            className="select-input"
            value={overrideLiftId}
            onChange={(e) => setOverrideLiftId(Number(e.target.value))}
          >
            {[1, 2, 3, 4].map((id) => (
              <option key={id} value={id}>
                Lift {id}
              </option>
            ))}
          </select>
          <select
            className="select-input"
            value={overrideState}
            onChange={(e) => setOverrideState(e.target.value)}
          >
            <option value="operational">operational</option>
            <option value="out_of_service">out_of_service</option>
          </select>
          <input
            type="number"
            min="0"
            max="100"
            className="text-input input-compact"
            placeholder="Load % (opt)"
            value={overrideLoad}
            onChange={(e) => setOverrideLoad(e.target.value)}
          />
          <button type="submit" className="btn btn-primary">
            Apply
          </button>
        </form>

        {fireLog.length > 0 && (
          <div className="fire-log-list">
            <h4>Fire Trigger History</h4>
            {fireLog.map((f, idx) => (
              <div key={idx} className="muted-text">
                t={f.timestamp}s — Triggered by <strong>{f.user_id}</strong> (recall floor F{f.recall_floor})
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
