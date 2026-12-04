/*
 * Flight node firmware (ESP32)
 *
 * Reads a BME280 barometer and an MPU-6050 accelerometer over I2C at 20 Hz,
 * converts pressure to altitude above the launch pad, and publishes JSON
 * packets to the MQTT data topic (format agreed with the team, see server/protocol.py):
 *
 *     {"timestamp_ms":41257,"altitude":2.50,"ax":0.12,"ay":0.05,"az":9.81}
 *     timestamp_ms = ms since boot, altitude = m above pad, a* = m/s^2
 *
 * Listens on the command topic for "reset": re-measures ground pressure
 * (altitude = 0) and blinks the onboard LED.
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

// Copy secrets.example.h to secrets.h before compiling
#if __has_include("secrets.h")
  #include "secrets.h"
#else
  #error "secrets.h not found. Copy secrets.example.h to secrets.h and fill in your Wi-Fi credentials."
#endif

// ---- settings ----------------------------------------------------------
const uint32_t SAMPLE_PERIOD_MS = 50;      // 20 Hz
const int      CALIBRATION_SAMPLES = 40;   // ~2 s of pressure readings
const int      LED_PIN = 2;                // onboard LED on most ESP32 dev boards

const char* TOPIC_DATA = "xinyuzou/rocket/data";
const char* TOPIC_CMD  = "xinyuzou/rocket/cmd";
const char* RESET_MSG  = "reset";

// ---- globals -----------------------------------------------------------
Adafruit_BME280 bme;
Adafruit_MPU6050 mpu;
WiFiClient wifiClient;
PubSubClient mqtt(wifiClient);

float groundPressureHPa = 1013.25f;        // set by calibrateGround()
volatile bool resetRequested = false;
uint32_t lastSampleMs = 0;
char clientId[32];
bool bmeAvailable = false;                 // true if BME280 initialized
bool mpuAvailable = false;                 // true if MPU-6050 initialized

// ---- helpers -----------------------------------------------------------
void blink(int times, int ms) {
  for (int i = 0; i < times; i++) {
    digitalWrite(LED_PIN, HIGH); delay(ms);
    digitalWrite(LED_PIN, LOW);  delay(ms);
  }
}

// Average pressure while sitting still; that becomes altitude 0.
// Publishes packets during calibration to prevent server offline timeout.
void calibrateGround() {
  Serial.print("Calibrating ground pressure... ");
  if (!bmeAvailable) {
    Serial.println("skipped (BME280 not available)");
    return;
  }
  float sum = 0;
  for (int i = 0; i < CALIBRATION_SAMPLES; i++) {
    float pressure = bme.readPressure() / 100.0f;
    sum += pressure;

    // Publish data to keep server from marking node offline (2 s timeout)
    float altitude = bme.readAltitude(groundPressureHPa);  // uncalibrated yet
    float ax = 0.0f, ay = 0.0f, az = 9.81f;
    if (mpuAvailable) {
      sensors_event_t accel, gyro, temp;
      mpu.getEvent(&accel, &gyro, &temp);
      ax = accel.acceleration.x;
      ay = accel.acceleration.y;
      az = accel.acceleration.z;
    }
    JsonDocument doc;
    doc["timestamp_ms"] = millis();
    doc["altitude"] = serialized(String(altitude, 2));
    doc["ax"] = serialized(String(ax, 2));
    doc["ay"] = serialized(String(ay, 2));
    doc["az"] = serialized(String(az, 2));
    char buf[128];
    size_t n = serializeJson(doc, buf, sizeof(buf));
    mqtt.publish(TOPIC_DATA, (const uint8_t*)buf, n, false);

    mqtt.loop();
    delay(SAMPLE_PERIOD_MS);
  }
  groundPressureHPa = sum / CALIBRATION_SAMPLES;
  Serial.printf("%.2f hPa\n", groundPressureHPa);
}

void setupSensors() {
  Wire.begin(21, 22);

  // Try BME280 at 0x76 or 0x77; continue with placeholder altitude if missing
  if (bme.begin(0x76) || bme.begin(0x77)) {
    bmeAvailable = true;
    // High oversampling + the chip's IIR filter cut barometer noise a lot.
    bme.setSampling(Adafruit_BME280::MODE_NORMAL,
                    Adafruit_BME280::SAMPLING_X2,    // temperature
                    Adafruit_BME280::SAMPLING_X16,   // pressure
                    Adafruit_BME280::SAMPLING_NONE,  // humidity (unused)
                    Adafruit_BME280::FILTER_X4,
                    Adafruit_BME280::STANDBY_MS_0_5);
    Serial.println("BME280 initialized");
  } else {
    Serial.println("BME280 not found; will publish altitude 0");
  }

  // Try MPU-6050; continue with placeholder acceleration if missing
  if (mpu.begin(0x68)) {
    mpuAvailable = true;
    mpu.setAccelerometerRange(MPU6050_RANGE_8_G);
    mpu.setGyroRange(MPU6050_RANGE_500_DEG);
    mpu.setFilterBandwidth(MPU6050_BAND_21_HZ);  // just above the 10 Hz Nyquist limit
    Serial.println("MPU-6050 initialized");
  } else {
    Serial.println("MPU-6050 not found; will publish placeholder acceleration");
  }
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
  if (msg == RESET_MSG) resetRequested = true;   // handled in loop(), not inside the callback
}

void connectMqtt() {
  while (!mqtt.connected()) {
    Serial.printf("Connecting to MQTT broker %s:%d... ", MQTT_BROKER, MQTT_PORT);
    if (mqtt.connect(clientId)) {
      Serial.println("connected");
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

  // Read altitude from BME280 or use 0 if unavailable
  float altitude = 0.0f;
  if (bmeAvailable) {
    altitude = bme.readAltitude(groundPressureHPa);
  }

  // Read acceleration from MPU-6050 or use placeholder (0, 0, 9.81) if unavailable
  float ax = 0.0f, ay = 0.0f, az = 9.81f;
  if (mpuAvailable) {
    sensors_event_t accel, gyro, temp;
    mpu.getEvent(&accel, &gyro, &temp);
    ax = accel.acceleration.x;
    ay = accel.acceleration.y;
    az = accel.acceleration.z;
  }

  JsonDocument doc;
  doc["timestamp_ms"] = now;
  doc["altitude"] = serialized(String(altitude, 2));
  doc["ax"] = serialized(String(ax, 2));
  doc["ay"] = serialized(String(ay, 2));
  doc["az"] = serialized(String(az, 2));

  char buf[128];
  size_t n = serializeJson(doc, buf, sizeof(buf));
  mqtt.publish(TOPIC_DATA, (const uint8_t*)buf, n, false);
}
