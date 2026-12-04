"""
Flight-data processing for the rocket telemetry ground station.

Pipeline (runs once per telemetry packet, 20 Hz):
  1. Smooth the barometric altitude with an exponential moving average (EMA).
  2. Estimate vertical speed as the least-squares slope of the smoothed
     altitude over a short sliding window (less noisy than a plain difference).
  3. Compute the total acceleration magnitude |a| (orientation-independent).
  4. Run a debounced, forward-only state machine that combines both sensors
     to detect the flight phase:

        PAD -> LAUNCH -> COAST -> APOGEE -> DESCENT -> LANDED

All thresholds live in CONFIG so they can be tuned on recorded test flights.

AI disclosure: drafted with help from Claude (Anthropic) and reviewed by the team.
"""

from collections import deque
import math

# Tunable parameters. Units: metres, seconds, g (1 g = 9.81 m/s^2).
CONFIG = {
    "ema_alpha": 0.2,             # altitude smoothing; lower = smoother but laggier
    "slope_window_s": 1.0,        # window for the vertical-speed fit
    # PAD -> LAUNCH: either an acceleration spike (a toss / motor burn)...
    "launch_accel_g": 2.0,
    "launch_accel_samples": 2,    # consecutive samples (2 x 50 ms = 100 ms)
    # ...or a sustained climb (elevator / stairs demo)
    "launch_climb_mps": 0.5,
    "launch_climb_s": 1.0,
    # LAUNCH -> COAST: acceleration back below this
    "coast_accel_g": 1.5,
    "coast_samples": 2,
    # COAST -> APOGEE: vertical speed at or below zero
    "apogee_samples": 3,
    "min_coast_s": 0.3,
    # APOGEE -> DESCENT: clearly falling
    "descent_mps": -0.3,
    "descent_samples": 5,
    # -> LANDED: still (speed ~0 and |a| ~1 g) for this long
    "still_mps": 0.2,
    "still_accel_tol_g": 0.15,
    "landed_s": 3.0,
}

PHASES = ["PAD", "LAUNCH", "COAST", "APOGEE", "DESCENT", "LANDED"]


def accel_magnitude(ax, ay, az):
    return math.sqrt(ax * ax + ay * ay + az * az)


def slope(times, values):
    """Least-squares slope of values vs. times. Returns 0.0 if undefined."""
    n = len(times)
    if n < 2:
        return 0.0
    mean_t = sum(times) / n
    mean_v = sum(values) / n
    num = sum((t - mean_t) * (v - mean_v) for t, v in zip(times, values))
    den = sum((t - mean_t) ** 2 for t in times)
    return num / den if den > 0 else 0.0


class FlightProcessor:
    def __init__(self, config=None):
        self.cfg = dict(CONFIG)
        if config:
            self.cfg.update(config)
        self.reset()

    def reset(self):
        """Back to PAD with no history (called on start and on a Reset command)."""
        self.phase = "PAD"
        self.alt_f = None            # filtered altitude (m)
        self.window = deque()        # (t_s, alt_f) pairs for the slope fit
        self.last_t = None
        self.max_alt = 0.0
        self.launch_t = None
        self.phase_t = None          # time the current phase started
        self.events = []             # [{"phase", "t", "alt"}] transitions this flight
        # debounce counters
        self.n_accel_high = 0
        self.climb_since = None
        self.n_coast = 0
        self.n_apogee = 0
        self.n_descent = 0
        self.still_since = None

    def update(self, pkt):
        """
        Process one packet {"t": ms, "alt": m, "ax": g, "ay": g, "az": g}.
        Returns a state dict for the dashboard.
        """
        t = pkt["t"] / 1000.0
        alt = float(pkt["alt"])
        a = accel_magnitude(pkt["ax"], pkt["ay"], pkt["az"])

        # The ESP32 clock restarting means the board rebooted: start fresh.
        if self.last_t is not None and t < self.last_t:
            self.reset()
        self.last_t = t

        # 1. Smooth altitude
        if self.alt_f is None:
            self.alt_f = alt
        else:
            k = self.cfg["ema_alpha"]
            self.alt_f = k * alt + (1 - k) * self.alt_f

        # 2. Vertical speed from a sliding-window fit
        self.window.append((t, self.alt_f))
        while self.window and t - self.window[0][0] > self.cfg["slope_window_s"]:
            self.window.popleft()
        vz = slope([w[0] for w in self.window], [w[1] for w in self.window])

        if self.phase != "PAD":
            self.max_alt = max(self.max_alt, self.alt_f)

        # 3./4. Phase detection
        self._step(t, a, vz)

        return {
            "t": t,
            "alt_raw": alt,
            "alt_f": round(self.alt_f, 3),
            "vz": round(vz, 3),
            "accel": round(a, 3),
            "phase": self.phase,
            "max_alt": round(self.max_alt, 3),
            "flight_time": round(self._flight_time(t), 2),
        }

    def _flight_time(self, t):
        """Seconds since launch; stops counting once landed."""
        if self.launch_t is None:
            return 0.0
        end = self.phase_t if self.phase == "LANDED" else t
        return end - self.launch_t

    # ---- state machine -------------------------------------------------

    def _enter(self, phase, t):
        self.phase = phase
        self.phase_t = t
        if phase == "LAUNCH":
            self.launch_t = t
            self.max_alt = self.alt_f
        self.events.append({"phase": phase, "t": round(t, 2), "alt": round(self.alt_f, 2)})

    def _is_still(self, t, a, vz):
        """True once the board has been motionless for landed_s seconds."""
        c = self.cfg
        if abs(vz) < c["still_mps"] and abs(a - 1.0) < c["still_accel_tol_g"]:
            if self.still_since is None:
                self.still_since = t
            return t - self.still_since >= c["landed_s"]
        self.still_since = None
        return False

    def _step(self, t, a, vz):
        c = self.cfg
        p = self.phase

        if p == "PAD":
            # Condition A: acceleration spike for N straight samples
            self.n_accel_high = self.n_accel_high + 1 if a > c["launch_accel_g"] else 0
            # Condition B: sustained climb (no spike, e.g. an elevator)
            if vz > c["launch_climb_mps"]:
                if self.climb_since is None:
                    self.climb_since = t
            else:
                self.climb_since = None
            spike = self.n_accel_high >= c["launch_accel_samples"]
            climb = self.climb_since is not None and t - self.climb_since >= c["launch_climb_s"]
            if spike or climb:
                self._enter("LAUNCH", t)

        elif p == "LAUNCH":
            # Motor burnout / hand release: thrust ends, rocket still rising
            self.n_coast = self.n_coast + 1 if a < c["coast_accel_g"] else 0
            if self.n_coast >= c["coast_samples"]:
                self._enter("COAST", t)

        elif p == "COAST":
            # Apogee: vertical speed crosses zero (after a minimum coast time)
            if t - self.phase_t >= c["min_coast_s"]:
                self.n_apogee = self.n_apogee + 1 if vz <= 0 else 0
                if self.n_apogee >= c["apogee_samples"]:
                    self._enter("APOGEE", t)

        elif p == "APOGEE":
            self.n_descent = self.n_descent + 1 if vz < c["descent_mps"] else 0
            if self.n_descent >= c["descent_samples"]:
                self._enter("DESCENT", t)
            elif self._is_still(t, a, vz):
                # A short hop (e.g. a toss) may never show a clear descent
                self._enter("LANDED", t)

        elif p == "DESCENT":
            if self._is_still(t, a, vz):
                self._enter("LANDED", t)
        # LANDED is terminal until a reset
