#pragma once

#include <Arduino.h>

struct PingOutcome {
  bool ok;
  String version;
  String raw;
  String mismatch;
  unsigned long latencyMs;
  int attempts;
};
