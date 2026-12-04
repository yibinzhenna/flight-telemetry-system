# Flight Telemetry System (EE 250 Final Project)

**Team:** Yibin ______, ______ ______

A miniature rocket flight computer and ground station. An ESP32 reads a barometer and an
accelerometer at 20 Hz and streams the readings over Wi-Fi with MQTT. A Python server on a
laptop filters the data, estimates vertical speed, and detects the flight phase in real
time (PAD → LAUNCH → COAST → APOGEE → DESCENT → LANDED). A web dashboard plots the flight
live and can send a reset command back to the ESP32.

```
 Node 1: ESP32 flight node                Node 2: laptop ground station
 ┌──────────────────────────┐   Wi-Fi    ┌──────────────────────────────────────────────┐
 │ BME280 + MPU-6050 (I2C)  │   MQTT     │ Mosquitto ──► app.py ──► dashboard (browser) │
 │ flight_node.ino  ────────┼──────────► │   broker     processing.py    Reset button   │
 │  .../rocket/data   ◄─────┼─────────── │ ◄──────────── .../rocket/cmd ◄───┘           │
 └──────────────────────────┘            └──────────────────────────────────────────────┘
```

## Repository layout

| Path | What it is |
| --- | --- |
| `firmware/flight_node/` | ESP32 firmware (C++, Arduino): sensors → MQTT, handles reset |
| `firmware/i2c_scanner/` | Wiring check: lists I2C devices and the barometer's chip ID |
| `server/protocol.py` | **The MQTT contract**: broker, topics, packet format (change settings here) |
| `server/processing.py` | Signal processing: EMA filter, vertical speed, phase state machine |
| `server/app.py` | Ground station: MQTT subscriber, CSV logger, Flask-SocketIO dashboard server |
| `server/templates/index.html` | Dashboard (Chart.js, bundled in `server/static/vendor/`) |
| `server/fake_flight.py` | Simulated ESP32 for testing without hardware |
| `server/test_processing.py` | Tests for the phase detector on simulated flights |
| `mosquitto.conf` | Broker config that lets the ESP32 connect over Wi-Fi |
| `data/` | Flight logs (`flight_<timestamp>.csv`), one per flight |

## MQTT topics

Broker for development: `broker.hivemq.com:1883` (public). For the demo: local Mosquitto.
All of this is defined once in `server/protocol.py`.

| Topic | Direction | Payload |
| --- | --- | --- |
| `xinyuzou/rocket/data` | ESP32 → server, 20 Hz | `{"timestamp_ms": 41257, "altitude": 2.50, "ax": 0.12, "ay": 0.05, "az": 9.81}` (ms, m, m/s²) |
| `xinyuzou/rocket/cmd` | dashboard → ESP32 | `reset` (QoS 1) |
| `xinyuzou/rocket/state` | server → anyone | `{"phase":"COAST","alt_f":3.1,"vz":1.8,"max_alt":3.4}` |

The server converts acceleration to g internally (9.81 m/s² ≈ 1 g). The dashboard shows the
flight node as online while packets arrive and offline after 2 s of silence.

## How to run

### 1. Install

- **Python 3.10+:** `cd server && pip install -r requirements.txt`
- **Mosquitto:** macOS `brew install mosquitto` · Windows: installer from mosquitto.org · Linux `sudo apt install mosquitto`
- **Arduino IDE 2** with the ESP32 board package (Boards Manager → "esp32" by Espressif). Then in
  Library Manager install: Adafruit BME280 Library, Adafruit MPU6050, Adafruit Unified Sensor,
  PubSubClient (Nick O'Leary), ArduinoJson (v7).

### 2. Try it without hardware (simulated flight)

On the public HiveMQ broker (default, needs internet), two terminals:

```bash
cd server && python app.py                  # 1: ground station → open http://localhost:5000
cd server && python fake_flight.py          # 2: simulated rocket flight
```

On a local broker instead, add `--broker localhost` to both and run `mosquitto -c mosquitto.conf -v`
in a third terminal.

`fake_flight.py --profile elevator` simulates a slow climb, and `--loop` repeats flights.
Press **Reset flight** on the dashboard to fly again.

### 3. Run with the real ESP32

1. Wire both sensors: VCC → 3V3, GND → GND, SDA → GPIO 21, SCL → GPIO 22.
   Power them from **3V3, not 5V**, so the ESP32's pins never see 5 V.
2. Flash `firmware/i2c_scanner` and open Serial Monitor (115200). You should see `0x68` and `0x76` or `0x77`.
3. Copy `firmware/flight_node/secrets.example.h` to `secrets.h` and fill in Wi-Fi. Keep
   `broker.hivemq.com` for now; for the local broker, put the laptop's IP address
   (macOS `ipconfig getifaddr en0`, Windows `ipconfig`).
4. Flash `firmware/flight_node`. Serial Monitor should show calibration, then "connected".
5. Run `python app.py` (add `--broker localhost` if using Mosquitto). The dashboard's
   status pill turns green when packets from the ESP32 arrive.

**Network tips:** the ESP32 only joins **2.4 GHz** networks with a plain password. USC Wi-Fi
(enterprise login, devices isolated from each other) won't work, so use a phone hotspot with both the
laptop and the ESP32 on it. If the ESP32 can't reach the broker, allow Mosquitto through the
laptop's firewall.

### 4. Tests

```bash
cd server && python -m pytest -q
```

## How the processing works

1. **Altitude:** the ESP32 converts pressure to metres above the pad with the barometric formula
   (ground pressure averaged for 2 s at boot and on reset). The BME280's oversampling and IIR filter
   reduce noise on the chip.
2. **Smoothing:** an exponential moving average (α = 0.2) on the server.
3. **Vertical speed:** least-squares slope of the smoothed altitude over the last 1 s.
4. **Phase detection:** a forward-only state machine with debouncing (each condition must hold for
   several samples) that combines both sensors:

| Transition | Condition |
| --- | --- |
| PAD → LAUNCH | \|a\| > 2 g for 2 samples, **or** climbing > 0.5 m/s for 1 s |
| LAUNCH → COAST | \|a\| < 1.5 g for 2 samples |
| COAST → APOGEE | vertical speed ≤ 0 for 3 samples (after ≥ 0.3 s of coast) |
| APOGEE → DESCENT | vertical speed < −0.3 m/s for 5 samples |
| APOGEE/DESCENT → LANDED | speed < 0.2 m/s and \|a\| ≈ 1 g for 3 s |

All thresholds are in `CONFIG` at the top of `server/processing.py`. They were tuned on simulated
flights and should be re-tuned with real test data from `data/`.

## External libraries

| Library | Used for | License |
| --- | --- | --- |
| Adafruit BME280, Adafruit MPU6050, Adafruit Unified Sensor | Sensor drivers (firmware) | BSD / MIT |
| PubSubClient | MQTT client on the ESP32 | MIT |
| ArduinoJson v7 | JSON packets on the ESP32 | MIT |
| Eclipse Mosquitto | MQTT broker | EPL / EDL |
| paho-mqtt | MQTT client in Python | EPL / EDL |
| Flask, Flask-SocketIO, simple-websocket | Web server + live updates | BSD / MIT |
| Chart.js 4.4.1, Socket.IO client 4.7.5 | Dashboard charts + live connection (bundled) | MIT |
| pytest | Tests | MIT |

## Known limitations

- Barometric altitude is only good to about ±1 m and the filter adds lag. Apogee is detected
  about 0.5–1 s after the true peak in simulation.
- Wi-Fi range limits real flights; real rockets use long-range radios (e.g. LoRa) and log onboard.
- Indoor tests (stairs, elevator, tosses) are much gentler than a real launch, and the MPU-6050
  saturates at 16 g, so thresholds would need re-tuning for a real rocket.

## AI tool disclosure

This project was developed with help from Claude (Anthropic), an AI assistant, which drafted
code, tests, and documentation. Every AI-assisted file says so in its header comment. The team
reviewed, tested, and is able to explain all code and design choices.
