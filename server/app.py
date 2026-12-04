"""
Ground station server.

- Subscribes to rocket/telemetry (MQTT) and runs every packet through
  FlightProcessor (filtering, vertical speed, phase detection).
- Pushes results to the browser dashboard over WebSockets (Flask-SocketIO)
  and republishes them on rocket/state.
- Logs every packet to data/flight_<timestamp>.csv for offline tuning.
- Forwards the dashboard's Reset button to the ESP32 on rocket/cmd.

    python app.py --broker localhost      then open http://localhost:5000

AI disclosure: drafted with help from Claude (Anthropic) and reviewed by the team.
"""

import argparse
import csv
import json
import os
import threading
import time
from datetime import datetime

import paho.mqtt.client as mqtt
from flask import Flask, render_template
from flask_socketio import SocketIO, emit

from processing import FlightProcessor

TOPIC_TELEMETRY = "rocket/telemetry"
TOPIC_CMD = "rocket/cmd"
TOPIC_STATE = "rocket/state"
TOPIC_STATUS = "rocket/status"

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
CSV_FIELDS = ["t", "alt_raw", "alt_f", "vz", "ax", "ay", "az", "accel", "phase"]

app = Flask(__name__)
socketio = SocketIO(app, async_mode="threading")

processor = FlightProcessor()
lock = threading.Lock()          # MQTT callbacks and SocketIO handlers run on different threads
mqtt_client = None
log = {"file": None, "writer": None}
node_status = {"value": "unknown", "last_packet": 0.0}


def new_log():
    """Close the current CSV (if any) and start a new one."""
    if log["file"]:
        log["file"].close()
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, f"flight_{datetime.now():%Y%m%d_%H%M%S}.csv")
    log["file"] = open(path, "w", newline="")
    log["writer"] = csv.DictWriter(log["file"], fieldnames=CSV_FIELDS)
    log["writer"].writeheader()
    print(f"[server] logging to {path}")


# ---- MQTT ----------------------------------------------------------------

def on_connect(client, userdata, flags, reason_code, properties):
    print(f"[server] MQTT connected ({reason_code})")
    client.subscribe([(TOPIC_TELEMETRY, 0), (TOPIC_STATUS, 1)])


def on_message(client, userdata, msg):
    if msg.topic == TOPIC_STATUS:
        node_status["value"] = msg.payload.decode()
        socketio.emit("node_status", {"status": node_status["value"]})
        return

    try:
        pkt = json.loads(msg.payload)
        pkt = {k: float(pkt[k]) for k in ("t", "alt", "ax", "ay", "az")}
    except (ValueError, KeyError, TypeError):
        print(f"[server] bad packet ignored: {msg.payload[:80]!r}")
        return

    with lock:
        n_events = len(processor.events)
        state = processor.update(pkt)
        new_events = processor.events[n_events:]
        if log["writer"]:
            log["writer"].writerow({**{k: state[k] for k in ("t", "alt_raw", "alt_f", "vz", "accel", "phase")},
                                    "ax": pkt["ax"], "ay": pkt["ay"], "az": pkt["az"]})

    node_status["last_packet"] = time.time()
    socketio.emit("telemetry", state)
    for ev in new_events:
        print(f"[server] phase -> {ev['phase']} at t={ev['t']}s, alt={ev['alt']} m")
        socketio.emit("phase_event", ev)
    client.publish(TOPIC_STATE, json.dumps({k: state[k] for k in ("phase", "alt_f", "vz", "max_alt")}))


# ---- Dashboard -----------------------------------------------------------

@app.route("/")
def index():
    return render_template("index.html")


@socketio.on("connect")
def on_browser_connect():
    # give a newly opened page (only that page) the current status and this flight's events
    emit("node_status", {"status": node_status["value"]})
    with lock:
        events = list(processor.events)
    for ev in events:
        emit("phase_event", ev)


@socketio.on("reset")
def on_reset():
    print("[server] reset requested from dashboard")
    with lock:
        processor.reset()
        new_log()
    mqtt_client.publish(TOPIC_CMD, "reset", qos=1)
    socketio.emit("reset_done")


def main():
    global mqtt_client
    ap = argparse.ArgumentParser(description="Rocket telemetry ground station")
    ap.add_argument("--broker", default="localhost", help="MQTT broker host")
    ap.add_argument("--mqtt-port", type=int, default=1883)
    ap.add_argument("--port", type=int, default=5000, help="dashboard port")
    args = ap.parse_args()

    new_log()
    mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="ground-station")
    mqtt_client.on_connect = on_connect
    mqtt_client.on_message = on_message
    mqtt_client.connect(args.broker, args.mqtt_port)
    mqtt_client.loop_start()           # MQTT runs on its own background thread

    print(f"[server] dashboard at http://localhost:{args.port}")
    try:
        socketio.run(app, host="0.0.0.0", port=args.port, allow_unsafe_werkzeug=True)
    finally:
        mqtt_client.loop_stop()
        if log["file"]:
            log["file"].close()


if __name__ == "__main__":
    main()
