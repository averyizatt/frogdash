#pragma once

#include <stdint.h>
#include "can_protocol.h"

// EngineSensorsPrototype: the DevKitC-1 reused beside the dedicated water/meth PCB.
// Existing pressure payload: 0x313. Existing knock payloads, relocated without changes:
// 307 -> 314, 308 -> 315, 301 -> 316 (knock commands only), 30A -> 317,
// 30B -> 318, 30C -> 319, 30D -> 31A, 30E -> 31B. Firmware target: 4.
// 0x31C-0x31F are kept for this module. This file is the same in DIYComfortControlModule
// shared/can_contract (the original) and in frogdash hardware/can_contract (the copy).
namespace can_protocol { namespace engine_sensors {
constexpr uint16_t COMMAND = 0x316;
constexpr const char* IMAGE_MARK = "ENGINE-SENSORS-DEVKITC1-IMAGE-1";
// Zero means this water/meth frame must not be published by the sensor-only build.
inline uint16_t outputId(uint16_t id) {
  switch (id) {
    case 0x307: return 0x314;
    case 0x308: return 0x315;
    case 0x30A: return 0x317;
    case 0x30B: return 0x318;
    case 0x30C: return 0x319;
    case 0x30D: return 0x31A;
    case 0x30E: return 0x31B;
    case 0x313: case 0x681: return id;
    default: return 0;
  }
}
inline bool knockCommand(uint8_t op) { return op >= 0x40 && op <= 0x4D; }
// The dash's request for the knock settings, 0x305 [40]: answered on 0x319 and 0x31A. The
// other boards may hear it too; each answers on its own IDs.
inline bool knockSettingsRequest(uint8_t length, const uint8_t* data) { return length >= 1 && data[0] == 0x40; }
// Looks for IMAGE_MARK in an image as it is written, piece by piece: the mark may lie across
// two pieces. This module starts no image without it (a water/meth image would run the pump).
class MarkFinder {
 public:
  void reset() { matched_ = 0; found_ = false; }
  bool found() const { return found_; }
  void feed(const uint8_t* data, uint32_t length) {
    for (uint32_t i = 0; i < length && !found_; ++i) {
      const char c = static_cast<char>(data[i]);
      while (matched_ > 0 && IMAGE_MARK[matched_] != c) matched_ = shorter(matched_);
      if (IMAGE_MARK[matched_] == c) ++matched_;
      found_ = IMAGE_MARK[matched_] == '\0';
    }
  }

 private:
  // The longest start of the mark, shorter than `length`, that its first `length` characters end with.
  static uint8_t shorter(uint8_t length) {
    for (uint8_t n = length - 1; n > 0; --n) {
      uint8_t i = 0;
      while (i < n && IMAGE_MARK[i] == IMAGE_MARK[length - n + i]) ++i;
      if (i == n) return n;
    }
    return 0;
  }
  uint8_t matched_ = 0;
  bool found_ = false;
};
}}  // namespace can_protocol::engine_sensors
