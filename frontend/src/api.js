const API_BASE = (
  process.env.REACT_APP_API_BASE || "http://localhost:5000"
).replace(/\/+$/, "");

async function requestJson(path, options = {}) {
  const response = await fetch(`${API_BASE}${path}`, {
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  });

  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const err = new Error(
      data.error || data.message || `Request failed (${response.status})`
    );
    err.status = response.status;
    err.data = data;
    throw err;
  }
  return data;
}

export function getState() {
  return requestJson("/state");
}

export function getRecommend({ floor, dir, dest, userId }) {
  const params = new URLSearchParams({
    floor: String(floor),
    dir,
    user_id: userId,
  });
  if (dest !== "" && dest !== null && dest !== undefined) {
    params.set("dest", String(dest));
  }
  return requestJson(`/recommend?${params.toString()}`);
}

export function setSimSpeed(speed) {
  return requestJson("/sim/speed", {
    method: "POST",
    body: JSON.stringify({ speed: Number(speed) }),
  });
}

export function setSimMode(mode) {
  return requestJson("/sim/mode", {
    method: "POST",
    body: JSON.stringify({ mode }),
  });
}

export function setLiftState(payload) {
  return requestJson("/set_state", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function triggerMedicalEmergency({ userId, floor, reason, confirm }) {
  return requestJson("/emergency/medical", {
    method: "POST",
    body: JSON.stringify({
      user_id: userId,
      floor: Number(floor),
      reason,
      confirm: Boolean(confirm),
    }),
  });
}

export function triggerFire({ userId, floor }) {
  const body = { user_id: userId };
  if (floor !== "" && floor !== null && floor !== undefined) {
    body.floor = Number(floor);
  }
  return requestJson("/fire/trigger", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function resetFire({ adminKey, userId }) {
  return requestJson("/fire/reset", {
    method: "POST",
    headers: { ADMIN_KEY: adminKey },
    body: JSON.stringify({ user_id: userId }),
  });
}

export function getEmergencyLog(adminKey) {
  return requestJson("/admin/emergency_log", {
    method: "GET",
    headers: { ADMIN_KEY: adminKey },
  });
}

export function setEmergencyVerdict({ adminKey, caseId, verdict }) {
  return requestJson(`/admin/emergency/${caseId}/verdict`, {
    method: "POST",
    headers: { ADMIN_KEY: adminKey },
    body: JSON.stringify({ verdict }),
  });
}
