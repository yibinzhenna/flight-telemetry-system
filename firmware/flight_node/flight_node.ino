/*
 * Flight node firmware (ESP32)
 *
 * Reads a BME280 barometer and an MPU-6050 accelerometer over I2C at 20 Hz,
 * converts pressure to altitude above the launch pad, and publishes JSON
 * packets to the MQTT topic rocket/telemetry:
 *
 *     {"t":12345,"alt":3.42,"ax":0.02,"ay":-0.01,"az":1.01}
 *     t = ms since boot, alt = m above pad, a* = acceleration in g
 *
 * Listens on rocket/cmd for "reset": re-measures ground pressure (altitude = 0)
 * and blinks the onboard LED. Publishes "online"/"offline" on rocket/status
 * (offline is the MQTT Last Will, sent by the broker if the board drops).
 *
 * Wiring (both sensors share the I2C bus):
 *     VCC -> 3V3   GND -> GND   SDA -> GPIO 21   SCL -> GPIO 22
 *
 * Libraries (Arduino Library Manager): Adafruit BME280, Adafruit MPU6050,
 * Adafruit Unified Sensor, PubSubClient (Nick O'Leary), ArduinoJson (v7).
 *
 * Copy secrets.example.h to secrets.h and fill in Wi-Fi and broker details.
 *
 * AI disclosure: drafted with help from Claude (Anthropic) and reviewed by the team.
 */

#include <WiFi.h>
#include <Wire.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <Adafruit_BME280.h>
#include <Adafruit_MPU6050.h>
#include <Adafruit_Sensor.h>
#include "secrets.h"

// ---- settings ----------------------------------------------------------
const uint32_t SAMPLE_PERIOD_MS = 50;      // 20 Hz
const int      CALIBRATION_SAMPLES = 40;   // ~2 s of pressure readings
const int      LED_PIN = 2;                // onboard LED on most ESP32 dev boards
const float    G = 9.80665f;               // m/s^2 per g

const char* TOPIC_TELEMETRY = "rocket/telemetry";
const char* TOPIC_CMD       = "rocket/cmd";
const char* TOPIC_STATUS    = "rocket/status";

// ---- globals -----------------------------------------------------------
Adafruit_BME280 bme;
Adafruit_MPU6050 mpu;
WiFiClient wifiClient;
PubSubClient mqtt(wifiClient);

float groundPressureHPa = 1013.25f;        // set by calibrateGround()
volatile bool resetRequested = false;
uint32_t lastSampleMs = 0;
char clientId[32];

// ---- helpers -----------------------------------------------------------
void blink(int times, int ms) {
  for (int i = 0; i < times; i++) {
    digitalWrite(LED_PIN, HIGH); delay(ms);
    digitalWrite(LED_PIN, LOW);  delay(ms);
  }
}

// Average pressure while sitting still; that becomes altitude 0.
void calibrateGround() {
  Serial.print("Calibrating ground pressure... ");
  float sum = 0;
  for (int i = 0; i < CALIBRATION_SAMPLES; i++) {
    sum += bme.readPressure() / 100.0f;    // Pa -> hPa
    delay(SAMPLE_PERIOD_MS);
  }
  groundPressureHPa = sum / CALIBRATION_SAMPLES;
  Serial.printf("%.2f hPa\n", groundPressureHPa);
}

void haltWithError(const char* msg) {
  Serial.println(msg);
  while (true) { blink(3, 100); delay(700); }  // fast triple blink = sensor error
}

void setupSensors() {
  Wire.begin(21, 22);

  // The BME280 module can sit at 0x76 or 0x77 depending on the board.
  if (!bme.begin(0x76) && !bme.begin(0x77)) {
    haltWithError("BME280 not found. Run the i2c_scanner sketch and check wiring. "
                  "(Chip ID 0x58 means the board is really a BMP280.)");
  }
  // High oversampling + the chip's IIR filter cut barometer noise a lot.
  bme.setSampling(Adafruit_BME280::MODE_NORMAL,
                  Adafruit_BME280::SAMPLING_X2,    // temperature
                  Adafruit_BME280::SAMPLING_X16,   // pressure
                  Adafruit_BME280::SAMPLING_NONE,  // humidity (unused)
                  Adafruit_BME280::FILTER_X4,
                  Adafruit_BME280::STANDBY_MS_0_5);

  if (!mpu.begin(0x68)) {
    haltWithError("MPU-6050 not found. Run the i2c_scanner sketch and check wiring.");
  }
  mpu.setAccelerometerRange(MPU6050_RANGE_8_G);
  mpu.setGyroRange(MPU6050_RANGE_500_DEG);
  mpu.setFilterBandwidth(MPU6050_BAND_21_HZ);    // just above the 10 Hz Nyquist limit of 20 Hz sampling
}

void connectWiFi() {
  if (WiFi.status() == WL_CONNECTED) return;
  Serial.printf("Connecting to Wi-Fi \"%s\"", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  while (WiFi.status() != WL_CONNECTED) {
    delay(500);
    Serial.print(".");
  }
  Serial.printf("\nWi-Fi connected, IP %s\n", WiFi.localIP().toString().c_str());
}

void onMqttMessage(char* topic, byte* payload, unsigned int length) {
  String msg;
  for (unsigned int i = 0; i < length; i++) msg += (char)payload[i];
  msg.trim();
  Serial.printf("Command on %s: %s\n", topic, msg.c_str());
  if (msg == "reset") resetRequested = true;   // handled in loop(), not inside the callback
}

void connectMqtt() {
  while (!mqtt.connected()) {
    Serial.printf("Connecting to MQTT broker %s:%d... ", MQTT_BROKER, MQTT_PORT);
    // Last Will: the broker publishes "offline" for us if we drop off.
    if (mqtt.connect(clientId, TOPIC_STATUS, 1, true, "offline")) {
      Serial.println("connected");
      mqtt.publish(TOPIC_STATUS, "online", true);
      mqtt.subscribe(TOPIC_CMD, 1);
    } else {
      Serial.printf("failed (state %d), retrying in 2 s\n", mqtt.state());
      delay(2000);
      connectWiFi();
    }
  }
}

// ---- main --------------------------------------------------------------
void setup() {
  Serial.begin(115200);
  pinMode(LED_PIN, OUTPUT);
  delay(500);
  Serial.println("\n=== Flight node starting ===");

  setupSensors();
  calibrateGround();

  snprintf(clientId, sizeof(clientId), "flight-node-%06llx", ESP.getEfuseMac() & 0xFFFFFF);
  connectWiFi();
  mqtt.setServer(MQTT_BROKER, MQTT_PORT);
  mqtt.setCallback(onMqttMessage);
  connectMqtt();

  blink(2, 150);   // ready
  lastSampleMs = millis();
}

void loop() {
  // Keep the links alive; reconnect if Wi-Fi or the broker dropped.
  if (WiFi.status() != WL_CONNECTED) connectWiFi();
  if (!mqtt.connected()) connectMqtt();
  mqtt.loop();

  if (resetRequested) {
    resetRequested = false;
    digitalWrite(LED_PIN, HIGH);
    calibrateGround();
    digitalWrite(LED_PIN, LOW);
    blink(3, 100);
  }

  // Non-blocking 20 Hz timer
  uint32_t now = millis();
  if (now - lastSampleMs < SAMPLE_PERIOD_MS) return;
  lastSampleMs += SAMPLE_PERIOD_MS;
  if (now - lastSampleMs > SAMPLE_PERIOD_MS) lastSampleMs = now;   // fell behind: resync

  // Barometric formula, relative to the pad (Adafruit's readAltitude uses it)
  float altitude = bme.readAltitude(groundPressureHPa);

  sensors_event_t accel, gyro, temp;
  mpu.getEvent(&accel, &gyro, &temp);

  JsonDocument doc;
  doc["t"]   = now;
  doc["alt"] = serialized(String(altitude, 3));
  doc["ax"]  = serialized(String(accel.acceleration.x / G, 3));
  doc["ay"]  = serialized(String(accel.acceleration.y / G, 3));
  doc["az"]  = serialized(String(accel.acceleration.z / G, 3));

  char buf[128];
  size_t n = serializeJson(doc, buf, sizeof(buf));
  mqtt.publish(TOPIC_TELEMETRY, (const uint8_t*)buf, n, false);
}
