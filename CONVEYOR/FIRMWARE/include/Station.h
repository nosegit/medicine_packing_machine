#ifndef STATION_H
#define STATION_H

#include <Arduino.h>
#include "L298NDriver.h"
#include "E18Sensor.h"

class Station {
private:
    // Pointers to the hardware objects
    L298NDriver* motor;
    E18Sensor* sensor;

    unsigned long previousMicros = 0;
    
public:    
    // Define the states
    enum class StationState {
        Open,     // Resting state (Fully open)
        Close,    // Resting state (Fully closed & sensor triggered)
        Opening,  // Active state (Motor moving to open)
        Closing   // Active state (Motor moving to close)
    };
    
    // Initialize the starting state
    StationState currentStationState = StationState::Closing;

    // Constructor receives memory addresses (pointers) of your objects
    Station(L298NDriver* motorPtr, E18Sensor* sensorPtr);

    void begin();

    // Trigger function
    void Open();
    void Close();

    // Non-blocking update loop where you will write your logic
    void update();
};

#endif