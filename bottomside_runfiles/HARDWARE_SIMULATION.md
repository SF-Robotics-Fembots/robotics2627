# Bottomside hardware simulation mode

This note documents the hardware-simulation option in `main.py` and where brief
source comments could help explain its intent.

## What changed

- `main.py` accepts the optional `--simulate-hardware` command-line flag.
- In simulation mode, `SimulatedShield` provides in-memory PWM channels in place
  of the PCA9685. Writes update Python attributes only; they cannot actuate
  physical thrusters.
- PCA9685, Blinka `board`, and `busio` imports now happen only when creating the
  real hardware shield. This lets simulation avoid initializing the I2C device.
- Normal hardware setup remains the default. Without the flag, `main.py`
  initializes the PCA9685 and applies the existing clock configuration.
- `pygame.init()` and `pygame.quit()` were removed from this entry point. This
  file did not use pygame for control, and initializing it could produce ALSA
  audio-device warnings on a headless system.

## How to run

From `bottomside_runfiles`:

```bash
# Use the in-memory PWM channels; no PCA9685 or HAT is required.
python3 main.py --simulate-hardware

# Use the real PCA9685 hardware (the default).
python3 main.py
```

Simulation covers the controller's network input, command processing, mixing,
and output calculations, but it does not validate the electrical PWM output,
ESC behavior, or actual thruster response. It still uses the configured
topside control server at `192.168.1.67:9090`; if that server is unavailable,
the existing connection retry loop will continue retrying.

## Suggested source comments

Comments are optional; these short explanations target decisions that may not be
obvious when someone later edits `main.py`.

1. **Above `SimulatedPWMChannel` / `SimulatedShield`:** explain that these
   stand-ins satisfy the interface the controller expects, but only store PWM
   values in memory and never touch hardware.
2. **At the `simulate_hardware` branch in `create_shield`:** explain that the
   flag avoids I2C/PCA9685 initialization for safe software testing.
3. **Above the hardware imports or real shield setup:** explain that the
   hardware-only imports are intentionally local so simulation can run without
   initializing or requiring the Pi HAT.
4. **Next to the CLI flag:** explain that simulation is opt-in and real hardware
   remains the default, preventing an accidental behavior change for normal
   deployments.

Avoid adding a comment to every line: the class names, flag, and status message
already make most of the implementation self-explanatory.
