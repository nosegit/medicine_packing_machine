#include <Arduino.h>
#include "SerialNode.h"
#include "Blinker.h"

// Instantiate the communication object
SerialNode comms;
Blinker blink;

void setup() {

    comms.begin(115200);

    blink.begin();

    // Wait for serial to initialize (useful for Leonardo/Mega)
    while (!Serial);

    Serial.println("SerialNode Test Started!");
    Serial.println("Type a command (e.g., S255, F1000) and press Enter:");
}

void loop() {
    
    blink.update();

    // 1. Constantly read incoming serial data
    comms.update();

    // 2. Check if a complete command has arrived
    if (comms.hasNewCommand()) {

        // Retrieve the parsed data
        char cmd = comms.getCommand();
        long val = comms.getValue();

        // Print it back to the serial monitor
        Serial.print("Parsed Command: [");
        Serial.print(cmd);
        Serial.print("] | Parsed Value: [");
        Serial.print(val);
        Serial.println("]");

        // 3. Clear the flag so SerialNode can accept the next command
        comms.clearCommand(); 
    }
}