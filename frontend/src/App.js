import React, { useCallback, useEffect, useState } from "react";
import "./theme.css";
import {
  getRecommend,
  getState,
  setSimMode,
  setSimSpeed,
  triggerFire,
  triggerMedicalEmergency,
} from "./api";
import AdminPanel from "./components/AdminPanel";
import HeroCard from "./components/HeroCard";
import IdentityScreen from "./components/IdentityScreen";
import LiftsList from "./components/LiftsList";
import ShaftStrip from "./components/ShaftStrip";

const FLOOR_OPTIONS = Array.from({ length: 21 }, (_, idx) => idx);

export default function App() {
  const [userId, setUserId] = useState("");
  const [activeTab, setActiveTab] = useState("main"); // "main" | "admin"

  const [simState, setSimState] = useState(null);
  const [connError, setConnError] = useState("");

  // Request form state
  const [floor, setFloor] = useState(0);
  const [dir, setDir] = useState("up");
  const [dest, setDest] = useState("");
  const [recommendation, setRecommendation] = useState(null);
  const [requestError, setRequestError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  // Medical emergency UI state
  const [medicalOpen, setMedicalOpen] = useState(false);
  const [medicalReason, setMedicalReason] = useState("medical");
  const [medicalConfirmed, setMedicalConfirmed] = useState(false);
  const [medicalResult, setMedicalResult] = useState(null);
  const [medicalError, setMedicalError] = useState("");

  // Fire state feedback
  const [fireMessage, setFireMessage] = useState("");

  const refreshState = useCallback(async () => {
    try {
      const data = await getState();
      setSimState(data);
      setConnError("");
    } catch (err) {
      setConnError(`Backend unreachable: ${err.message}`);
    }
  }, []);

  // Poll backend /state every 500ms once user enters ID
  useEffect(() => {
    if (!userId) return undefined;
    refreshState();
    const timer = setInterval(refreshState, 500);
    return () => clearInterval(timer);
  }, [userId, refreshState]);

  function handleFloorChange(nextFloor) {
    const f = Number(nextFloor);
    setFloor(f);
    if (f === 20 && dir === "up") setDir("down");
    if (f === 0 && dir === "down") setDir("up");
  }

  async function handleRecommend(e) {
    e.preventDefault();
    setRequestError("");
    setSubmitting(true);
    try {
      const res = await getRecommend({ floor, dir, dest, userId });
      setRecommendation(res);
      await refreshState();
    } catch (err) {
      setRequestError(err.message);
    } finally {
      setSubmitting(false);
    }
  }

  async function handleMedicalSubmit(e) {
    e.preventDefault();
    setMedicalError("");
    setMedicalResult(null);
    try {
      const res = await triggerMedicalEmergency({
        userId,
        floor,
        reason: medicalReason,
        confirm: medicalConfirmed,
      });
      setMedicalResult(res);
      setMedicalOpen(false);
      setMedicalConfirmed(false);
      await refreshState();
    } catch (err) {
      setMedicalError(err.message);
    }
  }

  async function handleFireClick() {
    setRequestError("");
    setMedicalError("");
    try {
      const res = await triggerFire({ userId, floor });
      setFireMessage(res.message || "Fire recall activated.");
      await refreshState();
    } catch (err) {
      setFireMessage(err.message);
    }
  }

  async function handleSpeedChange(speed) {
    try {
      await setSimSpeed(speed);
      await refreshState();
    } catch (err) {
      setConnError(err.message);
    }
  }

  async function handleModeChange(mode) {
    try {
      await setSimMode(mode);
      await refreshState();
    } catch (err) {
      setConnError(err.message);
    }
  }

  if (!userId) {
    return <IdentityScreen onSubmit={setUserId} />;
  }

  const fireActive = Boolean(simState?.fire_active);
  const fireRecallFloor = simState?.fire_recall_floor ?? 0;
  const isInitialLoading = simState === null && !connError;

  return (
    <div className="app-shell">
      <header className="top-bar">
        <div className="top-left">
          <span className="brand-mark">LIFTSENSE</span>
          <span className="user-pill">USER: {userId}</span>
          <button
            type="button"
            className="btn-link"
            onClick={() => {
              setUserId("");
              setRecommendation(null);
              setMedicalResult(null);
            }}
          >
            Switch
          </button>
          {isInitialLoading && (
            <span className="loading-strip" aria-live="polite">
              SYNC <span className="blink-cursor">_</span>
            </span>
          )}
        </div>

        <div className="top-controls">
          <div className="sim-group">
            <span className="sim-label">Speed</span>
            {[1, 2, 5].map((sp) => (
              <button
                key={sp}
                type="button"
                className={`btn-chip ${simState?.sim_speed === sp ? "btn-chip-active" : ""}`}
                onClick={() => handleSpeedChange(sp)}
              >
                {sp}x
              </button>
            ))}
          </div>

          <div className="sim-group">
            <span className="sim-label">Traffic</span>
            <select
              className="select-input select-compact"
              value={simState?.traffic_mode || "interfloor"}
              onChange={(e) => handleModeChange(e.target.value)}
            >
              <option value="interfloor">Interfloor</option>
              <option value="up-peak">Up-Peak</option>
              <option value="down-peak">Down-Peak</option>
              <option value="random">Random</option>
            </select>
          </div>

          <div className="tab-group">
            <button
              type="button"
              className={`btn-chip ${activeTab === "main" ? "btn-chip-active" : ""}`}
              onClick={() => setActiveTab("main")}
            >
              Dispatch
            </button>
            <button
              type="button"
              className={`btn-chip ${activeTab === "admin" ? "btn-chip-active" : ""}`}
              onClick={() => setActiveTab("admin")}
            >
              Admin
            </button>
          </div>
        </div>
      </header>

      {connError && <div className="banner banner-warn">{connError}</div>}

      {fireActive && (
        <div className="banner banner-fire" role="alert">
          <strong>FIRE RECALL ACTIVE:</strong> All elevators are returning non-stop to Floor{" "}
          {fireRecallFloor}. Request controls are disabled until an administrator resets fire mode.
          {fireMessage && <span className="banner-sub"> ({fireMessage})</span>}
        </div>
      )}

      {activeTab === "admin" ? (
        <main className="main-stack">
          <AdminPanel userId={userId} simState={simState} onStateRefresh={refreshState} />
        </main>
      ) : (
        <main className="main-stack">
          {/* Request + Safety Controls Bar */}
          <section className="panel controls-panel">
            <form className="dispatch-form" onSubmit={handleRecommend}>
              <div className="form-group">
                <label className="field-label" htmlFor="floor-select">
                  Your Floor
                </label>
                <select
                  id="floor-select"
                  className="select-input"
                  value={floor}
                  disabled={fireActive}
                  onChange={(e) => handleFloorChange(e.target.value)}
                >
                  {FLOOR_OPTIONS.map((f) => (
                    <option key={f} value={f}>
                      {f === 0 ? "0 (Lobby)" : `Floor ${f}`}
                    </option>
                  ))}
                </select>
              </div>

              <div className="form-group">
                <span className="field-label">Direction</span>
                <div className="dir-toggle">
                  <button
                    type="button"
                    className={`btn-dir ${dir === "up" ? "btn-dir-active" : ""}`}
                    disabled={fireActive || floor === 20}
                    onClick={() => setDir("up")}
                  >
                    &uarr; Up
                  </button>
                  <button
                    type="button"
                    className={`btn-dir ${dir === "down" ? "btn-dir-active" : ""}`}
                    disabled={fireActive || floor === 0}
                    onClick={() => setDir("down")}
                  >
                    &darr; Down
                  </button>
                </div>
              </div>

              <div className="form-group">
                <label className="field-label" htmlFor="dest-select">
                  Destination (Optional)
                </label>
                <select
                  id="dest-select"
                  className="select-input"
                  value={dest}
                  disabled={fireActive}
                  onChange={(e) => setDest(e.target.value)}
                >
                  <option value="">Not specified</option>
                  {FLOOR_OPTIONS.filter((f) => f !== floor).map((f) => (
                    <option key={f} value={f}>
                      {f === 0 ? "0 (Lobby)" : `Floor ${f}`}
                    </option>
                  ))}
                </select>
              </div>

              <div className="form-submit">
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={fireActive || submitting}
                >
                  {submitting ? (
                    <>
                      DISPATCHING <span className="blink-cursor">_</span>
                    </>
                  ) : (
                    "Get Recommended Lift"
                  )}
                </button>
              </div>
            </form>

            <div className="safety-actions">
              <button
                type="button"
                className="btn btn-medical"
                disabled={fireActive}
                onClick={() => {
                  setMedicalOpen((v) => !v);
                  setMedicalError("");
                }}
              >
                Medical Emergency
              </button>
              <button
                type="button"
                className="btn btn-fire"
                onClick={handleFireClick}
                title="Single-click Phase 1 Fire Recall (no confirmation)"
              >
                FIRE ALARM
              </button>
            </div>

            {requestError && <div className="inline-error">{requestError}</div>}

            {medicalOpen && !fireActive && (
              <form className="medical-confirm-box" onSubmit={handleMedicalSubmit}>
                <div className="medical-confirm-row">
                  <div className="form-group">
                    <label className="field-label" htmlFor="med-reason">
                      Emergency Reason (Floor {floor})
                    </label>
                    <select
                      id="med-reason"
                      className="select-input"
                      value={medicalReason}
                      onChange={(e) => setMedicalReason(e.target.value)}
                    >
                      <option value="medical">Medical</option>
                      <option value="injury">Injury</option>
                      <option value="other">Other</option>
                    </select>
                  </div>

                  <label className="checkbox-label">
                    <input
                      type="checkbox"
                      checked={medicalConfirmed}
                      onChange={(e) => setMedicalConfirmed(e.target.checked)}
                    />
                    Confirm real emergency dispatch (false alarms carry strikes)
                  </label>

                  <div className="row-actions">
                    <button type="submit" className="btn btn-primary">
                      Confirm Dispatch
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary"
                      onClick={() => {
                        setMedicalOpen(false);
                        setMedicalConfirmed(false);
                      }}
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              </form>
            )}

            {medicalError && <div className="inline-error">{medicalError}</div>}
            {medicalResult && (
              <div className="medical-alert">
                <strong>MEDICAL DISPATCH:</strong> {medicalResult.message}
                {medicalResult.clear_car_message && (
                  <span className="clear-car-tag">{medicalResult.clear_car_message}</span>
                )}
              </div>
            )}
          </section>

          {/* a) Hero Card */}
          <HeroCard
            recommendation={recommendation}
            fireActive={fireActive}
            fireRecallFloor={fireRecallFloor}
          />

          {/* b) All-Lifts List */}
          <LiftsList recommendation={recommendation} liveLifts={simState?.lifts} />

          {/* c) Compact Live Shaft Strip */}
          <ShaftStrip
            lifts={simState?.lifts}
            recommendedLiftId={recommendation?.recommended_lift}
          />
        </main>
      )}
    </div>
  );
}
