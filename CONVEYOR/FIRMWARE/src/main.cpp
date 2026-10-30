#include <Arduino.h>
#include "Blinker.h"
#include "E18Sensor.h"
#include "SerialNode.h"
#include "TB6600Driver.h"
#include "L298NDriver.h"

/* Step motor pins */
#define DIR_PIN 14
#define PUL_PIN 2
TB6600Driver Step_motor(DIR_PIN, PUL_PIN, -1);

/*linear motor pins */
uint8_t linear_motor_en[4] = {3, 4, 5, 6};
uint8_t linear_motor_in1[4] = {22, 24, 26, 28};
uint8_t linear_motor_in2[4] = {23, 25, 27, 29};




/* photo sensor pins */
uint8_t photo_pins[5] = {30, 32, 34, 36, 38}; 

Blinker blink;
SerialNode comm;






void setup() {

  blink.begin();
  comm.begin();

}

void loop() {

  blink.update();
  comm.update();

}      