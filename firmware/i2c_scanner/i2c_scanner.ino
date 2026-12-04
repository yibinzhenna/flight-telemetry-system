/*
 * I2C scanner: lists every device on the bus. Run this first after wiring.
 * Expected: 0x68 (MPU-6050) and 0x76 or 0x77 (BME280).
 * Also prints the barometer's chip ID: 0x60 = BME280, 0x58 = BMP280.
 *
 * AI disclosure: drafted with help from Claude (Anthropic) and reviewed by the team.
 */
#include <Wire.h>

void setup() {
  Serial.begin(115200);
  delay(500);
  Wire.begin(21, 22);
}

void loop() {
  Serial.println("Scanning I2C bus...");
  int found = 0;
  for (uint8_t addr = 1; addr < 127; addr++) {
    Wire.beginTransmission(addr);
    if (Wire.endTransmission() == 0) {
      found++;
      Serial.printf("  device at 0x%02X", addr);
      if (addr == 0x68) Serial.print("  (MPU-6050)");
      if (addr == 0x76 || addr == 0x77) {
        Wire.beginTransmission(addr);
        Wire.write(0xD0);                    // chip ID register
        Wire.endTransmission();
        Wire.requestFrom(addr, (uint8_t)1);
        uint8_t id = Wire.read();
        Serial.printf("  (barometer, chip ID 0x%02X: %s)", id,
                      id == 0x60 ? "BME280" : id == 0x58 ? "BMP280" : "unknown");
      }
      Serial.println();
    }
  }
  if (!found) Serial.println("  nothing found: check VCC/GND/SDA(21)/SCL(22)");
  delay(3000);
}
