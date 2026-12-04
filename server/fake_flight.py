"""
Fake ESP32 flight node.

Generates realistic simulated flights and publishes them to MQTT exactly like
the real firmware does, so the server and dashboard can be developed and
demoed without hardware. It also listens for the "reset" command.

    python fake_flight.py                      # one rocket flight, then idle on the pad
    python fake_flight.py --loop               # repeat flights forever
    python fake_flight.py --profile elevator   # slow climb, no acceleration spike

AI disclosure: drafted with help from Claude (Anthropic) and reviewed by the team.
"""

import argparse
import json
import random
import time

G = 9.81
RATE_HZ = 20
DT = 1.0 / RATE_HZ


def simulate_flight(profile="rocket", alt_noise=0.15, accel_noise=0.02, seed=None):
    """
    Yield (alt_m, ax_g, ay_g, az_g) samples at 20 Hz for one flight.

    The accelerometer reports specific force, which is what a real IMU
    measures: about 1 g sitting still, about 0 g in free fall, and more than
    1 g while being pushed upward.
    """
    rng = random.Random(seed)
    h, v = 0.0, 0.0
    phases = []

    if profile == "rocket":
        # pad 3 s, boost 1 s at +15 m/s^2, coast to apogee, chute at -3 m/s, landed 5 s
        phases = [("pad", 3.0), ("boost", 1.0), ("coast", None), ("chute", None), ("ground", 5.0)]
    elif profile == "elevator":
        # pad 3 s, ride up 10 m at ~1.2 m/s, stop, ride back down, rest
        phases = [("pad", 3.0), ("lift_up", 10.0), ("hold", 3.0), ("lift_down", 10.0), ("ground", 5.0)]
    else:
        raise ValueError(f"unknown profile {profile}")

    for name, duration in phases:
        t = 0.0
        while True:
            # dynamics for this phase: net acceleration (m/s^2) and specific force (g)
            if name in ("pad", "ground", "hold"):
                acc, v = 0.0, 0.0
                force = 1.0
            elif name == "boost":
                acc = 15.0
                force = (acc + G) / G
            elif name == "coast":
                acc = -G
                force = 0.0
                if v <= 0:
                    break
            elif name == "chute":
                v, acc = -3.0, 0.0
                force = 1.0
                if h <= 0:
                    h = 0.0
                    break
            elif name in ("lift_up", "lift_down"):
                target = 1.2 if name == "lift_up" else -1.2
                ramp = min(t, duration - t)          # gentle start/stop
                v = target * min(1.0, ramp / 1.0)
                acc = 0.0
                force = 1.0
            v += acc * DT
            h = max(0.0, h + v * DT)
            # put the force on z, with a little wobble on x/y
            ax = rng.gauss(0, accel_noise)
            ay = rng.gauss(0, accel_noise)
            az = force + rng.gauss(0, accel_noise)
            yield (h + rng.gauss(0, alt_noise), ax, ay, az)
            t += DT
            if duration is not None and t >= duration:
                break


def main():
    import paho.mqtt.client as mqtt

    ap = argparse.ArgumentParser(description="Simulated ESP32 flight node")
    ap.add_argument("--broker", default="localhost")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--profile", choices=["rocket", "elevator"], default="rocket")
    ap.add_argument("--loop", action="store_true", help="repeat flights forever")
    args = ap.parse_args()

    state = {"reset": False}

    def on_connect(client, userdata, flags, reason_code, properties):
        print(f"[fake] connected to {args.broker}:{args.port}")
        client.subscribe("rocket/cmd", qos=1)
        client.publish("rocket/status", "online", qos=1, retain=True)

    def on_message(client, userdata, msg):
        if msg.payload.decode().strip() == "reset":
            print("[fake] reset received: restarting from the pad")
            state["reset"] = True

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="fake-flight-node")
    client.will_set("rocket/status", "offline", qos=1, retain=True)
    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(args.broker, args.port)
    client.loop_start()

    start = time.monotonic()
    try:
        while True:
            print(f"[fake] starting {args.profile} flight")
            for alt, ax, ay, az in simulate_flight(args.profile):
                if state["reset"]:
                    state["reset"] = False
                    break
                t_ms = int((time.monotonic() - start) * 1000)
                pkt = {"t": t_ms, "alt": round(alt, 3), "ax": round(ax, 3),
                       "ay": round(ay, 3), "az": round(az, 3)}
                client.publish("rocket/telemetry", json.dumps(pkt), qos=0)
                time.sleep(DT)
            if not args.loop:
                # sit on the pad sending ground readings until a reset or Ctrl-C
                print("[fake] flight done; idling on the pad (Ctrl-C to quit)")
                rng = random.Random()
                while not state["reset"]:
                    t_ms = int((time.monotonic() - start) * 1000)
                    pkt = {"t": t_ms, "alt": round(rng.gauss(0, 0.15), 3),
                           "ax": 0.0, "ay": 0.0, "az": 1.0}
                    client.publish("rocket/telemetry", json.dumps(pkt), qos=0)
                    time.sleep(DT)
                state["reset"] = False
    except KeyboardInterrupt:
        pass
    finally:
        client.publish("rocket/status", "offline", qos=1, retain=True)
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    main()
