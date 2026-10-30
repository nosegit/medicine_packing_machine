#ifndef SERIALNODE_H
#define SERIALNODE_H

#include <Arduino.h>

class SerialNode {
  private:
    String inputBuffer;
    
    char currentCommand;
    long currentValue;
    bool newDataAvailable;

  public:
    SerialNode();
    
    void begin(long baudRate);
    void update();
    
    // Functions to retrieve the parsed data
    bool hasNewCommand();
    char getCommand();
    long getValue();
    void clearCommand();
};

#endif