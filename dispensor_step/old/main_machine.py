import serial
import time
import sys
from gpiozero import DigitalInputDevice
import pycrc  

# --- CONFIGURATION ---
MOTOR_PORT = "/dev/ttyUSB0"
SENSOR_PIN = 17  # GPIO 17 (Physical Pin 11)
MOTOR_ID = 1
SPEED = 20

class MotorDriver:
    def __init__(self, driverSerial):
        self.driverSerial = driverSerial

    def setStepAngle(self, id, stepAngle):
        cmd = [id, 0x06, 0x00, 0x00, stepAngle//256, stepAngle%256, 0, 0]
        crc = pycrc.ModbusCRC(cmd[0:6])
        cmd[6], cmd[7] = crc & 0xFF, crc >> 8
        self.driverSerial.write(cmd)
        time.sleep(0.05)

    def setSubdivision(self, id, subdivision):
        cmd = [id, 0x06, 0x00, 0x01, 0x00, subdivision, 0, 0]
        crc = pycrc.ModbusCRC(cmd[0:6])
        cmd[6], cmd[7] = crc & 0xFF, crc >> 8
        self.driverSerial.write(cmd)
        time.sleep(0.05)

    def setSpeed(self, id, speed):
        cmd = [id, 0x06, 0x00, 0x08, speed//256, speed%256, 0, 0]
        crc = pycrc.ModbusCRC(cmd[0:6])
        cmd[6], cmd[7] = crc & 0xFF, crc >> 8
        self.driverSerial.write(cmd)
        time.sleep(0.3)

    def setForwardRunCmd(self, id):
        cmd = [id, 0x05, 0x00, 0x04, 0xFF, 0x00, 0, 0]
        crc = pycrc.ModbusCRC(cmd[0:6])
        cmd[6], cmd[7] = crc & 0xFF, crc >> 8
        self.driverSerial.write(cmd)

    def setForwardStopCmd(self, id):
        cmd = [id, 0x05, 0x00, 0x04, 0x00, 0x00, 0, 0]
        crc = pycrc.ModbusCRC(cmd[0:6])
        cmd[6], cmd[7] = crc & 0xFF, crc >> 8
        self.driverSerial.write(cmd)

    def setReverseStopCmd(self, id):
        cmd = [id, 0x05, 0x00, 0x05, 0x00, 0x00, 0, 0]
        crc = pycrc.ModbusCRC(cmd[0:6])
        cmd[6], cmd[7] = crc & 0xFF, crc >> 8
        self.driverSerial.write(cmd)

class MedicineCounter:
    def __init__(self, gpio_pin):
        # Initialize sensor with pull-up (Safe for DST Board logic)
        # bounce_time=0.02 prevents double-counting 1 pill
        self.sensor = DigitalInputDevice(gpio_pin, pull_up=True, bounce_time=0.02)
        self.count = 0
        
        # When signal goes LOW (Blocked), call the count function
        self.sensor.when_activated = self._increment_count

    def _increment_count(self):
        self.count += 1
        self.display_count()

    def display_count(self):
        # \r overwrites the line so it looks like a real-time counter
        sys.stdout.write(f"\r[ STATUS ] Motor Running... Total Pills: {self.count}   ")
        sys.stdout.flush()

    def reset(self):
        self.count = 0
        print(f"\n[ EVENT ] Counter Reset to 0.")

# --- MAIN EXECUTION ---
if __name__ == "__main__":
    # 1. Setup Motor Serial
    while True:
        try:
            driverSerial = serial.Serial(MOTOR_PORT, 9600, timeout=1)
            myMotorDrive = MotorDriver(driverSerial)
            print(f"[ OK ] Motor Driver Connected on {MOTOR_PORT}")
            break
        except Exception as e:
            print(f"[ ERR ] Waiting for Motor... ({e})")
            time.sleep(2)

    # 2. Setup Sensor
    try:
        pill_counter = MedicineCounter(SENSOR_PIN)
        print(f"[ OK ] Sensor Active on GPIO {SENSOR_PIN}")
    except Exception as e:
        print(f"[ ERR ] Sensor Failed: {e}")
        sys.exit(1)

    # 3. Configure Motor Parameters
    myMotorDrive.setStepAngle(MOTOR_ID, 180)
    myMotorDrive.setSubdivision(MOTOR_ID, 32)
    myMotorDrive.setSpeed(MOTOR_ID, SPEED)
    myMotorDrive.setForwardStopCmd(MOTOR_ID) # Ensure stopped at boot

    print("\n--- CONTROLS ---")
    print(" [S] : START Motor & Dispensing")
    print(" [C] : STOP Motor")
    print(" [R] : RESET Count")
    print(" [Q] : QUIT Program")
    print("----------------")

    # 4. Main Loop
    try:
        while True:
            # Read 1 character from keyboard
            char = sys.stdin.read(1).lower()
            
            if char == 's':
                print(f"\n[ CMD ] STARTING MOTOR...")
                myMotorDrive.setForwardRunCmd(MOTOR_ID)
                
            elif char == 'c':
                print(f"\n[ CMD ] STOPPING MOTOR...")
                myMotorDrive.setForwardStopCmd(MOTOR_ID)
                print(f"[ INFO ] Final Batch Count: {pill_counter.count}")
                
            elif char == 'r':
                pill_counter.reset()
                
            elif char == 'q':
                print("\n[ EXIT ] Shutting down system.")
                myMotorDrive.setForwardStopCmd(MOTOR_ID)
                break
                
    except KeyboardInterrupt:
        print("\n[ STOP ] Emergency Stop Triggered.")
        myMotorDrive.setForwardStopCmd(MOTOR_ID)