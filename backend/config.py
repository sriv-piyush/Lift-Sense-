"""Central configuration for LiftSense.

All tunable building, kinematic, dispatch, emergency, fire, and simulation
constants live in this single file.
"""

import os

# --- Building geometry ---
MIN_FLOOR = 0
MAX_FLOOR = 20
NUM_LIFTS = 4
FLOOR_HEIGHT_M = 3.0

# --- Kinematics & door cycle ---
V_MAX = 2.5                 # Maximum cruise speed (m/s)
ACCEL = 1.0                 # Acceleration / deceleration (m/s^2)
DOOR_OPEN_S = 2.0           # Door opening duration (s)
DOOR_CLOSE_S = 2.0          # Door closing duration (s)
DWELL_BASE_S = 3.0          # Minimum door dwell time (s)
DWELL_PER_PAX_S = 0.8       # Additional dwell per passenger boarding/alighting (s)

# --- Capacity & crowd penalties ---
CAPACITY_PAX = 13           # Rated cabin capacity (passengers)
SOFT_LOAD_START = 0.50      # Load fraction where soft crowd penalty begins
HARD_LOAD_LIMIT = 0.85      # Hard eligibility cutoff for normal dispatch
LOAD_PEN_MAX_S = 60.0       # Max soft crowd penalty at HARD_LOAD_LIMIT (s)
STARVATION_PEN_BASE_S = 60.0    # Base penalty when all lifts >= HARD_LOAD_LIMIT (s)
STARVATION_PEN_SLOPE_S = 120.0  # Extra linear penalty slope over 0.85..1.0 (s)
STARVATION_RECHECK_S = 5.0      # Re-check interval when flagged crowded (s)

# --- Cost function weights ---
W_RIDE = 0.5                # Ride time weight (waiting perceived ~2x worse than riding)
W_SYS = 0.3                 # System disruption weight for onboard passengers
RIDE_EXTRA_FACTOR = 0.5     # Multiplier for estimated ride_extra when dest is omitted

# --- Tie-breaking, hysteresis & reservations ---
TIE_EPS_S = 1.0             # Cost difference within which ties break deterministically
HYST_MARGIN_S = 5.0         # Minimum absolute improvement required to reassign (s)
HYST_PCT = 0.10             # Minimum relative improvement (10%) to reassign
COMMIT_LOCK_S = 5.0         # Do not reassign if current lift arrives within this (s)
RESERVATION_TTL_S = 90.0    # Reservation expiry duration (s)
DUPLICATE_WINDOW_S = 10.0   # Window for returning cached assignment for same call (s)

# --- Call aging ---
AGING_RELAX_S = 60.0        # Halve crowd penalty after waiting this long (s)
AGING_FORCE_S = 120.0       # Zero out soft crowd penalty after waiting this long (s)

# --- Medical emergency ---
EMERG_COOLDOWN_S = 120.0    # Per-user cooldown between emergency calls (s)
EMERG_MAX_CONCURRENT = 2    # Max active emergencies (never hijack all 4 lifts)
EMERG_STRIKES_LIMIT = 3     # False alarms before admin approval is required
EMERG_LOAD_LIMIT = 0.70     # Max post-express load fraction (room for stretcher)

# --- Fire mode ---
FIRE_RECALL_FLOOR = 0       # Primary Phase-1 fire recall floor (ground/lobby)
FIRE_ALT_FLOOR = 1          # Alternate recall floor if fire is at floor 0

# --- Simulation engine ---
SIM_TICK_S = 0.25           # Simulation step size in simulated seconds
SIM_SPEED = 1               # Default simulation speed multiplier
SIM_SPEED_OPTIONS = (1, 2, 5)
SIM_SEED = 42               # Deterministic seed for background traffic

BACKGROUND_PATHS = {
    1: [3, 6, 15, 7, 4, 14],
    2: [1, 10, 18, 5, 12],
    3: [20, 9, 2, 16],
    4: [8, 19, 3, 11, 6],
}

IDLE_PARK_FLOORS = {1: 0, 2: 7, 3: 14, 4: 20}
UP_PEAK_PARK_FLOORS = {1: 0, 2: 0, 3: 7, 4: 14}
DOWN_PEAK_PARK_FLOORS = {1: 7, 2: 14, 3: 20, 4: 20}

# --- Security ---
ADMIN_KEY = os.environ.get("ADMIN_KEY", "liftsense-admin-dev")
