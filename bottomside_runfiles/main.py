import argparse
import queue
import threading
import time

import thrusters


IP_SERVER = "192.168.1.67"


class SimulatedPWMChannel:
    def __init__(self):
        self.duty_cycle = 0


class SimulatedShield:
    def __init__(self):
        self.channels = {
            channel: SimulatedPWMChannel()
            for channel in range(16)
        }


def create_shield(simulate_hardware):
    if simulate_hardware:
        print("SIMULATION MODE: PWM writes will not reach physical hardware.")
        return SimulatedShield()

    import adafruit_pca9685
    import board
    import busio

    i2c = busio.I2C(board.SCL, board.SDA, frequency=50000)
    shield = adafruit_pca9685.PCA9685(i2c)

    # Configure the PCA9685 external clock at approximately 100 Hz.
    shield.mode1_reg = 0x10
    shield.mode1_reg = 0x10 | 0x40
    shield.prescale_reg = 60
    shield.mode1_reg = 0x40 | 0x20
    time.sleep(0.005)
    return shield


def main(simulate_hardware=False):
    shield = create_shield(simulate_hardware)

    errors = queue.Queue()
    reconnect_delay_seconds = 1

    def run_thrusters():
        while True:
            try:
                thrusters.main(IP_SERVER, shield)
            except ConnectionError as exc:
                print(
                    f"Control connection failed: {exc}; "
                    f"retrying in {reconnect_delay_seconds}s"
                )
                time.sleep(reconnect_delay_seconds)
            except Exception as exc:
                errors.put(exc)
                return
            else:
                errors.put(RuntimeError("Thruster controller exited unexpectedly"))
                return

    thruster_thread = threading.Thread(target=run_thrusters, name="thrusters")
    thruster_thread.start()
    thruster_thread.join()

    if not errors.empty():
        raise RuntimeError("Thruster controller failed") from errors.get()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--simulate-hardware",
        action="store_true",
        help="use in-memory PWM channels instead of the PCA9685",
    )
    args = parser.parse_args()
    main(simulate_hardware=args.simulate_hardware)
