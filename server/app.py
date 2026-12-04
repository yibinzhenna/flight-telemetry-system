"""
Ground station server.

- Subscribes to the ESP32's data topic (MQTT) and runs every packet through
  FlightProcessor (filtering, vertical speed, phase detection).
- Pushes results to the browser dashboard over WebSockets (Flask-SocketIO)
  and republishes them on the state topic.
- Logs every packet to data/flight_<timestamp>.csv for offline tuning.
- Forwards the dashboard's Reset button to the ESP32 on the command topic.
- Shows the flight node as online while packets keep arriving.

Topics, broker and data format are defined in protocol.py.

    python app.py                       # uses the broker in protocol.py
    python app.py --broker localhost    # e.g. local Mosquitto
    then open http://localhost:5000

AI disclosure: drafted with help from Claude (Anthropic) and reviewed by the team.
"""

import argparse
import csv
import json
import os
import threading
import time
import uuid
from datetime import datetime

import paho.mqtt.client as mqtt
from flask import Flask, render_template
from flask_socketio import SocketIO, emit

import protocol
from processing import FlightProcessor

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
CSV_FIELDS = ["t", "alt_raw", "alt_f", "vz", "ax", "ay", "az", "accel", "phase"]
OFFLINE_AFTER_S = 2.0            # no packets for this long = flight node offline

app = Flask(__name__)
socketio = SocketIO(app, async_mode="threading")

processor = FlightProcessor()
lock = threading.Lock()          # MQTT callbacks and SocketIO handlers run on different threads
mqtt_client = None
log = {"file": None, "writer": None}
node = {"status": "offline", "last_packet": 0.0}
reset_state = {"dashboard_reset_time": 0.0}  # ignore command echo within 1 s of dashboard reset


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


def set_node_status(status):
    if node["status"] != status:
        node["status"] = status
        print(f"[server] flight node {status}")
        socketio.emit("node_status", {"status": status})


def watch_node():
    """Background thread: mark the node offline when packets stop arriving."""
    while True:
        if time.time() - node["last_packet"] > OFFLINE_AFTER_S:
            set_node_status("offline")
        time.sleep(0.5)


# ---- MQTT ----------------------------------------------------------------

def on_connect(client, userdata, flags, reason_code, properties):
    print(f"[server] MQTT connected ({reason_code}), listening on {protocol.TOPIC_DATA} and {protocol.TOPIC_CMD}")
    client.subscribe(protocol.TOPIC_DATA, qos=0)
    client.subscribe(protocol.TOPIC_CMD, qos=1)


def on_message(client, userdata, msg):
    # Handle reset commands on the command topic
    if msg.topic == protocol.TOPIC_CMD:
        cmd = msg.payload.decode(errors="replace").strip()
        if cmd == protocol.RESET_MSG:
            with lock:
                # Ignore echo if dashboard reset within last second
                elapsed = time.time() - reset_state["dashboard_reset_time"]
                if elapsed < 1.0:
                    print(f"[server] reset command received (dashboard echo, {elapsed:.2f}s ago)")
                    return
                print("[server] reset command received from MQTT")
                processor.reset()
                new_log()
            socketio.emit("reset_done")
        return

    # Handle telemetry data on the data topic
    try:
        pkt = protocol.parse_packet(msg.payload)
    except ValueError as e:
        print(f"[server] ignored {msg.payload[:80]!r}: {e}")
        return

    node["last_packet"] = time.time()
    set_node_status("online")

    with lock:
        n_events = len(processor.events)
        state = processor.update(pkt)
        new_events = processor.events[n_events:]
        if log["writer"]:
            log["writer"].writerow({**{k: state[k] for k in ("t", "alt_raw", "alt_f", "vz", "accel", "phase")},
                                    "ax": round(pkt["ax"], 4), "ay": round(pkt["ay"], 4), "az": round(pkt["az"], 4)})

    socketio.emit("telemetry", state)
    for ev in new_events:
        print(f"[server] phase -> {ev['phase']} at t={ev['t']}s, alt={ev['alt']} m")
        socketio.emit("phase_event", ev)
    client.publish(protocol.TOPIC_STATE, json.dumps({k: state[k] for k in ("phase", "alt_f", "vz", "max_alt")}))


# ---- Dashboard -----------------------------------------------------------

@app.route("/")
def index():
    return render_template("index.html")


@socketio.on("connect")
def on_browser_connect():
    # give a newly opened page (only that page) the current status and this flight's events
    emit("node_status", {"status": node["status"]})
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
        reset_state["dashboard_reset_time"] = time.time()  # ignore echo within 1 s
    mqtt_client.publish(protocol.TOPIC_CMD, protocol.RESET_MSG, qos=1)
    socketio.emit("reset_done")


def main():
    global mqtt_client
    ap = argparse.ArgumentParser(description="Rocket telemetry ground station")
    ap.add_argument("--broker", default=protocol.BROKER, help="MQTT broker host")
    ap.add_argument("--mqtt-port", type=int, default=protocol.PORT)
    ap.add_argument("--port", type=int, default=5000, help="dashboard port")
    args = ap.parse_args()

    new_log()
    # unique client ID: on a public broker, a duplicate ID kicks the other client off
    mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                              client_id=f"ground-station-{uuid.uuid4().hex[:8]}")
    mqtt_client.on_connect = on_connect
    mqtt_client.on_message = on_message
    print(f"[server] connecting to MQTT broker {args.broker}:{args.mqtt_port}")
    mqtt_client.connect(args.broker, args.mqtt_port)
    mqtt_client.loop_start()           # MQTT runs on its own background thread (auto-reconnects)
    threading.Thread(target=watch_node, daemon=True).start()

    print(f"[server] dashboard at http://localhost:{args.port}")
    try:
        socketio.run(app, host="0.0.0.0", port=args.port, allow_unsafe_werkzeug=True)
    finally:
        mqtt_client.loop_stop()
        if log["file"]:
            log["file"].close()


if __name__ == "__main__":
    main()
