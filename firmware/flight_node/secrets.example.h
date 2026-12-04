// Copy this file to secrets.h (same folder) and fill in your values.
// secrets.h is in .gitignore so passwords never get committed.
#pragma once

#define WIFI_SSID     "your-wifi-name"       // must be 2.4 GHz; the ESP32 can't join 5 GHz networks
#define WIFI_PASSWORD "your-wifi-password"

// IP address of the laptop running Mosquitto (find it with `ipconfig` / `ifconfig`)
#define MQTT_BROKER   "192.168.1.50"
#define MQTT_PORT     1883
