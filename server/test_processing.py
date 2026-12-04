"""
Offline tests for the phase detector, using simulated flights (no MQTT needed).

    cd server && python -m pytest -q        (or: python test_processing.py)

AI disclosure: drafted with help from Claude (Anthropic) and reviewed by the team.
"""

from fake_flight import simulate_flight, RATE_HZ
from processing import FlightProcessor


def run(profile, seed):
    proc = FlightProcessor()
    states = []
    for i, (alt, ax, ay, az) in enumerate(simulate_flight(profile, seed=seed)):
        pkt = {"t": int(i * 1000 / RATE_HZ), "alt": alt, "ax": ax, "ay": ay, "az": az}
        states.append(proc.update(pkt))
    return proc, states


def test_rocket_flight_hits_every_phase_in_order():
    for seed in range(20):
        proc, _ = run("rocket", seed)
        phases = [e["phase"] for e in proc.events]
        assert phases == ["LAUNCH", "COAST", "APOGEE", "DESCENT", "LANDED"], (seed, phases)


def test_apogee_is_near_the_true_peak():
    # true peak of the simulated rocket is about 19 m
    for seed in range(20):
        proc, _ = run("rocket", seed)
        apogee = next(e for e in proc.events if e["phase"] == "APOGEE")
        assert 17.0 < proc.max_alt < 20.5, (seed, proc.max_alt)
        assert apogee["alt"] > 16.0, (seed, apogee)


def test_no_false_launch_while_sitting_on_the_pad():
    proc = FlightProcessor()
    import random
    rng = random.Random(1)
    for i in range(20 * 60):                     # one minute of noisy pad data
        proc.update({"t": i * 50, "alt": rng.gauss(0, 0.15),
                     "ax": rng.gauss(0, 0.02), "ay": rng.gauss(0, 0.02), "az": 1 + rng.gauss(0, 0.02)})
    assert proc.phase == "PAD"


def test_elevator_launches_from_sustained_climb():
    for seed in range(10):
        proc, _ = run("elevator", seed)
        assert proc.events and proc.events[0]["phase"] == "LAUNCH", seed


def test_reset_and_reboot_return_to_pad():
    proc, _ = run("rocket", 0)
    assert proc.phase == "LANDED"
    proc.reset()
    assert proc.phase == "PAD" and proc.events == []
    proc, _ = run("rocket", 0)
    proc.update({"t": 0, "alt": 0, "ax": 0, "ay": 0, "az": 1})   # clock went backwards
    assert proc.phase == "PAD"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
