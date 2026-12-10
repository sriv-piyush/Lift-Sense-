import React, { useState } from "react";

export default function IdentityScreen({ onSubmit }) {
  const [name, setName] = useState("");
  const [error, setError] = useState("");

  function handleSubmit(e) {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) {
      setError("Please enter your name or user ID.");
      return;
    }
    onSubmit(trimmed);
  }

  return (
    <div className="screen-zero">
      <form className="identity-card" onSubmit={handleSubmit}>
        <div className="brand-mark">LIFTSENSE</div>
        <h1>Smart Elevator Dispatch Advisor</h1>
        <p className="muted-text">
          Enter your name or ID to identify dispatch, medical, and safety requests.
        </p>

        <label className="field-label" htmlFor="user-id-input">
          Name / User ID
        </label>
        <input
          id="user-id-input"
          type="text"
          className="text-input"
          placeholder="e.g. alex, nurse_1"
          value={name}
          onChange={(e) => {
            setName(e.target.value);
            if (error) setError("");
          }}
          autoFocus
        />
        {error && <div className="inline-error">{error}</div>}

        <button type="submit" className="btn btn-primary btn-full">
          Continue
        </button>
      </form>
    </div>
  );
}
