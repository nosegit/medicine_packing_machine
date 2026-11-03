#include <Arduino.h>
#include "Blinker.h"
#include "E18Sensor.h"
#include "SerialNode.h"
#include "TB6600Driver.h"
#include "L298NDriver.h"
#include "Station.h"


void task_update();
void state_update();
bool open_station_n_function(uint8_t n);
bool close_station_n_function(uint8_t n);
bool home_function();
bool move_to_station_n_time_function(uint8_t n);

enum class SystemState{
  Home,
  OpenStation_n,
  MoveToStation_n,
  CloseStation_n
};

SystemState CurrentState = SystemState::Home;
uint8_t Select_station = 0;

bool prev_home_read = true;
uint8_t move_to_station_cnt = 0;


/* Step motor pins */
#define DIR_PIN 14
#define PUL_PIN 2
#define ENA_PIN -1
TB6600Driver step_motor(DIR_PIN, PUL_PIN, ENA_PIN);

/*linear motor pins */
uint8_t linear_motor_en[4] = {3, 4, 5, 6};
uint8_t linear_motor_in1[4] = {22, 24, 26, 28};
uint8_t linear_motor_in2[4] = {23, 25, 27, 29};
L298NDriver linear_motors[4] = {
  L298NDriver(linear_motor_en[0], linear_motor_in1[0], linear_motor_in2[0]),
  L298NDriver(linear_motor_en[1], linear_motor_in1[1], linear_motor_in2[1]),
  L298NDriver(linear_motor_en[2], linear_motor_in1[2], linear_motor_in2[2]),
  L298NDriver(linear_motor_en[3], linear_motor_in1[3], linear_motor_in2[3])
};


/* photo sensor pins */
uint8_t photo_pins[5] = {30, 31, 32, 33, 34}; 
E18Sensor photo_sensors[5] = {
  E18Sensor(photo_pins[0]),
  E18Sensor(photo_pins[1]),
  E18Sensor(photo_pins[2]),
  E18Sensor(photo_pins[3]),
  E18Sensor(photo_pins[4])
};

Station stations[4] = {
  Station(&linear_motors[0], &photo_sensors[0]),
  Station(&linear_motors[1], &photo_sensors[1]),
  Station(&linear_motors[2], &photo_sensors[2]),
  Station(&linear_motors[3], &photo_sensors[3])
};


/* sTA  */
Blinker blink;
SerialNode comm;

void setup() {

  blink.begin();
  comm.begin(115200);

  /* stations */
  for(int i = 0; i < 4; i++){
    stations[i].begin();
  }

  /* conveyor */
  photo_sensors[4].begin();
  step_motor.setDir(false);
  step_motor.begin();
  step_motor.stop();

}

void loop() {

  blink.update();
  comm.update();
  task_update();
  state_update();

  for(int i = 0; i < 4; i++){
    stations[i].update();
  }

}


void task_update(){

  if(!comm.hasNewCommand()) return;

  char func = comm.getCommand();
  long value = comm.getValue();


  switch(func){
    case 'S': Select_station = value%4;  CurrentState = SystemState::MoveToStation_n; break;
  }

}

void state_update(){
  switch (CurrentState){
    case SystemState::Home : home_function(); break;
    case SystemState::OpenStation_n : if(open_station_n_function(Select_station)){ CurrentState = SystemState::MoveToStation_n; move_to_station_cnt = 0; } break;
    case SystemState::MoveToStation_n : move_to_station_n_time_function(1); break;
    case SystemState::CloseStation_n : if(close_station_n_function(Select_station)){ CurrentState = SystemState::Home; } break;
  }
}

bool open_station_n_function(uint8_t n){
  
  if(stations[n].currentStationState == Station::StationState::Open){
    return true;
  }

  if(stations[n].currentStationState == Station::StationState::Close){
    stations[n].Open();
  }

  return false;
}

bool close_station_n_function(uint8_t n){
  if(stations[n].currentStationState == Station::StationState::Close){
    return true;
  }

  if(stations[n].currentStationState == Station::StationState::Open){
    stations[n].Close();
  }
  
  return false;
}
bool home_function(){

  if (!photo_sensors[4].isDetected()){
    step_motor.move();
    return false;
  }

  step_motor.stop();
  step_motor.resetPosition();
  return true;
}


bool move_to_station_n_time_function(uint8_t n){

  step_motor.move();

  bool current_home_read = photo_sensors[5].isDetected();
  if(!prev_home_read && current_home_read){ move_to_station_cnt++; }

  if(move_to_station_cnt == n){
    return true;
  }

  prev_home_read = current_home_read;
  return false;
}





