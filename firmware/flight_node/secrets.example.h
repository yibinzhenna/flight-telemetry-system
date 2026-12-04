// Copy this file to secrets.h (same folder) and fill in your values.
// secrets.h is in .gitignore so passwords never get committed.
#pragma once

#define WIFI_SSID     "your-wifi-name"       // must be 2.4 GHz; the ESP32 can't join 5 GHz networks
#define WIFI_PASSWORD "your-wifi-password"

// Public test broker for now. For the demo, use the IP of the laptop running
// Mosquitto instead (find it with `ipconfig getifaddr en0` on macOS, `ipconfig` on Windows)
#define MQTT_BROKER   "broker.hivemq.com"
#define MQTT_PORT     1883
