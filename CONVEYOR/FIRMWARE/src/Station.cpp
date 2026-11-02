#include "Station.h"

// Constructor
Station::Station(L298NDriver* motorPtr, E18Sensor* sensorPtr) {
  motor = motorPtr;
  sensor = sensorPtr;

  currentStationState = StationState::Closing;
}

void Station::begin() {
  motor->begin();
  sensor->begin();

  motor->setSpeed(255);
}

// Kick off the sequence
void Station::Open() {
  
  // Set direction and start moving
  motor->setDir(1);
  motor->move();

  currentStationState = StationState::Opening;
  previousMicros = micros();
}

void Station::Close(){

  // Set direction and start moving
  motor->setDir(0);
  motor->move();

  currentStationState = StationState::Closing;
  previousMicros = micros();
}

// The continuous background task
void Station::update() {
  if (currentStationState == StationState::Close || currentStationState == StationState::Open) return;

  switch (currentStationState){
    case StationState::Close : break;
    case StationState::Open : break;
    case StationState::Closing : 
      if(micros()-previousMicros > 3e6){ // 3sec
        motor->stop();
        currentStationState = StationState::Close;
      } 
      break;
    case StationState::Opening : 
      // if(sensor->isDetected()){
      //   motor->stop(); 
      //   currentStationState = StationState::Open; 
      // }
      if(micros()-previousMicros > 3e6){ // 3sec
        motor->stop();
        currentStationState = StationState::Open;
      } 
      break;

  }
  
  
}