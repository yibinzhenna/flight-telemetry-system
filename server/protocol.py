"""
The MQTT contract shared by the ESP32 firmware, the ground station, and the
simulator. Change settings HERE only (e.g. when switching to the local broker).

Data packet sent by the ESP32 at 20 Hz on TOPIC_DATA:

    {"timestamp_ms": 41257, "altitude": 2.50, "ax": 0.12, "ay": 0.05, "az": 9.81}

    timestamp_ms  ms since the ESP32 booted
    altitude      metres above the launch pad
    ax, ay, az    acceleration in m/s^2 (about 9.81 on one axis at rest)

Command: the string "reset" on TOPIC_CMD.

AI disclosure: drafted with help from Claude (Anthropic) and reviewed by the team.
"""

import json

BROKER = "broker.hivemq.com"   # public test broker; switch to the laptop's IP for the demo
PORT = 1883

TOPIC_DATA = "xinyuzou/rocket/data"
TOPIC_CMD = "xinyuzou/rocket/cmd"
TOPIC_STATE = "xinyuzou/rocket/state"   # processed results, published by the ground station
RESET_MSG = "reset"

G = 9.80665                    # m/s^2 per g


def parse_packet(payload):
    """
    Turn an ESP32 data message into the processor's internal units
    (t in ms, alt in m, acceleration in g). Raises ValueError if malformed.
    """
    try:
        d = json.loads(payload)
        return {
            "t": float(d["timestamp_ms"]),
            "alt": float(d["altitude"]),
            "ax": float(d["ax"]) / G,
            "ay": float(d["ay"]) / G,
            "az": float(d["az"]) / G,
        }
    except (KeyError, TypeError, json.JSONDecodeError) as e:
        raise ValueError(f"bad packet: {e}") from e


def make_packet(t_ms, alt_m, ax_g, ay_g, az_g):
    """Build a data message in the ESP32's format (used by the simulator)."""
    return json.dumps({
        "timestamp_ms": int(t_ms),
        "altitude": round(alt_m, 2),
        "ax": round(ax_g * G, 2),
        "ay": round(ay_g * G, 2),
        "az": round(az_g * G, 2),
    })
