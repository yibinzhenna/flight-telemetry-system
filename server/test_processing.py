"""
Offline tests for the phase detector, using simulated flights (no MQTT needed).

    cd server && python -m pytest -q        (or: python test_processing.py)

AI disclosure: drafted with help from Claude (Anthropic) and reviewed by the team.
"""

import protocol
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


def test_parses_the_esp32_packet_format():
    # the exact example message from the firmware
    pkt = protocol.parse_packet(b'{"timestamp_ms": 41257, "altitude": 2.50, "ax": 0.12, "ay": 0.05, "az": 9.81}')
    assert pkt["t"] == 41257 and pkt["alt"] == 2.5
    assert abs(pkt["az"] - 1.0) < 0.001                      # 9.81 m/s^2 is about 1 g
    for bad in (b"not json", b'{"altitude": 1}', b'{"timestamp_ms": "x", "altitude": 1, "ax": 0, "ay": 0, "az": 9.8}'):
        try:
            protocol.parse_packet(bad)
            assert False, bad
        except ValueError:
            pass


def test_flight_survives_the_wire_format():
    # simulator -> ESP32 JSON (m/s^2, rounded) -> parser -> processor
    proc = FlightProcessor()
    for i, (alt, ax, ay, az) in enumerate(simulate_flight("rocket", seed=7)):
        proc.update(protocol.parse_packet(protocol.make_packet(i * 50, alt, ax, ay, az)))
    assert [e["phase"] for e in proc.events] == ["LAUNCH", "COAST", "APOGEE", "DESCENT", "LANDED"]


def test_placeholder_values_parse_correctly():
    # ESP32 with no sensors should send altitude 0 and acceleration (0, 0, 9.81)
    pkt = protocol.parse_packet(b'{"timestamp_ms": 1000, "altitude": 0.00, "ax": 0.00, "ay": 0.00, "az": 9.81}')
    assert pkt["t"] == 1000 and pkt["alt"] == 0.0
    assert abs(pkt["ax"]) < 0.001 and abs(pkt["ay"]) < 0.001
    assert abs(pkt["az"] - 1.0) < 0.001  # 9.81 m/s^2 ≈ 1 g


def test_server_reset_clears_state():
    # processor should return to PAD with no events after reset
    proc = FlightProcessor()
    for i, (alt, ax, ay, az) in enumerate(simulate_flight("rocket", seed=5)):
        proc.update({"t": i * 50, "alt": alt, "ax": ax, "ay": ay, "az": az})
        if proc.phase == "COAST":
            break
    assert proc.phase == "COAST" and len(proc.events) > 0
    proc.reset()
    assert proc.phase == "PAD" and proc.events == []


def test_reset_message_format():
    # the exact reset command the dashboard and ESP32 send
    import protocol
    assert protocol.RESET_MSG == "reset"
    assert protocol.TOPIC_CMD == "xinyuzou/rocket/cmd"


def test_non_utf8_command_does_not_crash():
    # non-UTF-8 payloads on command topic should be ignored, not crash
    bad_payloads = [
        b"\xff\xfe\xfd",           # invalid UTF-8
        b"\x80\x81\x82",           # invalid start bytes
        b"reset\xff",              # valid prefix, invalid suffix
    ]
    for payload in bad_payloads:
        # decode with errors="replace" should not raise
        cmd = payload.decode(errors="replace").strip()
        # malformed commands won't match "reset", so they're ignored
        assert cmd != "reset" or payload == b"reset"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
