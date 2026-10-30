#include "SerialNode.h"

SerialNode::SerialNode() {
  inputBuffer = "";
  inputBuffer.reserve(32);
  currentCommand = '\0';
  currentValue = 0;
  newDataAvailable = false;
}

void SerialNode::begin(long baudRate) {
  Serial.begin(baudRate);
}

void SerialNode::update() {
  // Only process if we aren't waiting for the main loop to clear the last command
  if (newDataAvailable) return; 

  while (Serial.available() > 0) {
    char inChar = (char)Serial.read();
    
    if (inChar == '\n') {
      inputBuffer.trim();
      
      if (inputBuffer.length() > 0) {
        // Parse and store the command
        currentCommand = toupper(inputBuffer.charAt(0));
        currentValue = inputBuffer.substring(1).toInt();
        
        // Raise the flag
        newDataAvailable = true; 
      }
      
      inputBuffer = "";
      break; // Exit the while loop to let the main loop process the flag immediately
    } else {
      inputBuffer += inChar;
    }
  }
}

bool SerialNode::hasNewCommand() {
  return newDataAvailable;
}

char SerialNode::getCommand() {
  return currentCommand;
}

long SerialNode::getValue() {
  return currentValue;
}

void SerialNode::clearCommand() {
  newDataAvailable = false;
}