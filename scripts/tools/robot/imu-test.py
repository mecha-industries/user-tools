#!/usr/bin/env python3
"""IMU diagnostic test, reading live data from an MPU6050 over I2C - mirrors mecha10-nodes'
own `imu` crate's real hardware controller defaults exactly (bus `/dev/i2c-1`, address `0x68`,
gyro scale +/-250 deg/s, accel scale +/-2g), so this is the real hardware path, not an
approximation. Talks to /dev/i2c-N directly via the I2C_SLAVE ioctl - no smbus2/smbus
dependency, standard library only. Requires I2C enabled on the Pi (`dtparam=i2c_arm=on` in
/boot/firmware/config.txt, or run `first-boot.sh`). If detection is uncertain, run
`i2c-test.sh` first to confirm the device is seen and on the expected bus/address.

Usage:
    ./scripts/tools/robot/imu-test.py
    ./scripts/tools/robot/imu-test.py --bus 1 --address 0x68 --rate 10 --duration 5
    ./scripts/tools/robot/imu-test.py --duration 0   # run until Ctrl+C
"""

import argparse
import fcntl
import os
import sys
import time

I2C_SLAVE = 0x0703

PWR_MGMT_1 = 0x6B
WHO_AM_I = 0x75
ACCEL_XOUT_H = 0x3B
EXPECTED_WHO_AM_I = 0x68

ACCEL_SCALE = 16384.0
GYRO_SCALE = 131.0


class I2CBus:
    def __init__(self, bus: int):
        self.bus = bus
        self.path = f"/dev/i2c-{bus}"
        self.fd = os.open(self.path, os.O_RDWR)

    def _set_address(self, address: int):
        fcntl.ioctl(self.fd, I2C_SLAVE, address)

    def write_byte_data(self, address: int, register: int, value: int):
        self._set_address(address)
        os.write(self.fd, bytes([register, value]))

    def read_byte_data(self, address: int, register: int) -> int:
        self._set_address(address)
        os.write(self.fd, bytes([register]))
        return os.read(self.fd, 1)[0]

    def read_block_data(self, address: int, register: int, length: int) -> bytes:
        self._set_address(address)
        os.write(self.fd, bytes([register]))
        return os.read(self.fd, length)

    def close(self):
        os.close(self.fd)


def to_signed16(high: int, low: int) -> int:
    value = (high << 8) | low
    return value - 65536 if value & 0x8000 else value


def parse_address(value: str) -> int:
    return int(value, 0)


def main():
    p = argparse.ArgumentParser(description="MPU6050 IMU diagnostic test over I2C")
    p.add_argument("--bus", type=int, default=1, help="I2C bus number, e.g. 1 for /dev/i2c-1 (default: 1)")
    p.add_argument("--address", type=parse_address, default=0x68, help="I2C address, hex or decimal (default: 0x68)")
    p.add_argument("--rate", type=float, default=10, help="samples per second to print (default: 10)")
    p.add_argument("--duration", type=float, default=5, help="seconds to run, 0 = until Ctrl+C (default: 5)")
    args = p.parse_args()

    if not sys.platform.startswith("linux"):
        print("error: imu-test.py only works on Linux (needs /dev/i2c-N) - run it on the robot's Pi", file=sys.stderr)
        sys.exit(1)

    try:
        bus = I2CBus(args.bus)
    except FileNotFoundError:
        print(
            f"error: I2C bus {args.bus} (/dev/i2c-{args.bus}) not found.\n"
            "Check that I2C is enabled (dtparam=i2c_arm=on) and the bus number is correct.\n"
            "Run i2c-test.sh first to confirm detection and the correct bus/address.",
            file=sys.stderr,
        )
        sys.exit(1)
    except PermissionError:
        print(
            f"error: permission denied opening /dev/i2c-{args.bus}.\n"
            "Add your user to the i2c group and re-login: sudo usermod -aG i2c $USER",
            file=sys.stderr,
        )
        sys.exit(1)

    try:
        try:
            bus.write_byte_data(args.address, PWR_MGMT_1, 0x00)
        except OSError:
            print(
                f"error: no device acknowledged at address {hex(args.address)} on bus {args.bus} - "
                "check wiring and run i2c-test.sh first to confirm detection and the correct bus/address.",
                file=sys.stderr,
            )
            sys.exit(1)

        try:
            who_am_i = bus.read_byte_data(args.address, WHO_AM_I)
        except OSError:
            print(
                f"error: no device acknowledged at address {hex(args.address)} on bus {args.bus} - "
                "check wiring and run i2c-test.sh first to confirm detection and the correct bus/address.",
                file=sys.stderr,
            )
            sys.exit(1)
        if who_am_i != EXPECTED_WHO_AM_I:
            print(
                f"warning: WHO_AM_I returned {hex(who_am_i)}, expected {hex(EXPECTED_WHO_AM_I)} "
                "for a genuine MPU6050 - continuing anyway (some clone boards report a different value)",
                file=sys.stderr,
            )

        period = 1.0 / args.rate if args.rate > 0 else 0
        end_time = time.monotonic() + args.duration if args.duration > 0 else None

        print(f"reading MPU6050 on bus {args.bus} at address {hex(args.address)} ({args.rate} Hz)...")

        while end_time is None or time.monotonic() < end_time:
            try:
                data = bus.read_block_data(args.address, ACCEL_XOUT_H, 14)
            except OSError:
                print(
                    f"error: no device acknowledged at address {hex(args.address)} on bus {args.bus} - "
                    "check wiring and run i2c-test.sh first to confirm detection and the correct bus/address.",
                    file=sys.stderr,
                )
                sys.exit(1)

            accel_x = to_signed16(data[0], data[1]) / ACCEL_SCALE
            accel_y = to_signed16(data[2], data[3]) / ACCEL_SCALE
            accel_z = to_signed16(data[4], data[5]) / ACCEL_SCALE
            temp_raw = to_signed16(data[6], data[7])
            gyro_x = to_signed16(data[8], data[9]) / GYRO_SCALE
            gyro_y = to_signed16(data[10], data[11]) / GYRO_SCALE
            gyro_z = to_signed16(data[12], data[13]) / GYRO_SCALE
            temp_c = temp_raw / 340.0 + 36.53

            print(
                f"accel(g): x={accel_x:+.3f} y={accel_y:+.3f} z={accel_z:+.3f}  "
                f"gyro(deg/s): x={gyro_x:+7.2f} y={gyro_y:+7.2f} z={gyro_z:+7.2f}  "
                f"temp: {temp_c:.1f}C"
            )

            if period:
                time.sleep(period)
    except KeyboardInterrupt:
        print()
    finally:
        bus.close()


if __name__ == "__main__":
    main()
