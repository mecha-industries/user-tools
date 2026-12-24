# Mecha10 User Tools

[![CI](https://github.com/mecha-industries/user-tools/actions/workflows/pr.yml/badge.svg?branch=main)](https://github.com/mecha-industries/user-tools/actions/workflows/pr.yml) ![License](https://img.shields.io/badge/license-Unknown-blue) ![Last commit](https://img.shields.io/github/last-commit/mecha-industries/user-tools) ![Top language](https://img.shields.io/github/languages/top/mecha-industries/user-tools)

Public distribution repository for the Mecha10 CLI and Launcher binaries, and for the
robot setup/diagnostic tools used to bring up a new mecha10 robot.

## Install the CLI

Install the Mecha10 CLI on your development machine:

```bash
curl -fsSL https://mecha.industries/api/install.sh | sh
```

Variables go *after* the pipeline, on the `sh` side: `curl` only reads its own environment, so a
variable set before `curl` never reaches the `sh` the pipe hands it to.

```bash
curl -fsSL https://mecha.industries/api/install.sh | MECHA10_VERSION=5.4.1 sh
curl -fsSL https://mecha.industries/api/install.sh | MECHA10_INSTALL_DIR=/usr/local/bin sh
curl -fsSL https://mecha.industries/api/install.sh | MECHA10_API_URL=https://mecha.industries/api sh
```

Supported platforms: macOS (Apple Silicon), Linux x86_64.

## Install the Launcher

Install the Mecha10 Launcher on your robot/edge device:

```bash
curl -fsSL https://mecha.industries/api/install-launcher.sh | sh
```

Same rule applies — variables go after the pipeline, on the `sh` side:

```bash
curl -fsSL https://mecha.industries/api/install-launcher.sh | MECHA10_NO_SERVICE=1 sh
curl -fsSL https://mecha.industries/api/install-launcher.sh | MECHA10_API_URL=https://mecha.industries/api sh
```

To install over SSH instead of running the curl one-liner directly on the robot, clone this
repo first — `--mode ssh` runs `./scripts/install-launcher.sh` from a local checkout, not via
`curl | sh` (requires `sshpass`: `brew install sshpass` on macOS, `apt install sshpass` on
Linux):

```bash
git clone https://github.com/mecha-industries/user-tools.git
cd user-tools
./scripts/install-launcher.sh --mode ssh --host 192.168.1.50 --ssh-password secret123
```

Supported platforms: Linux x86_64, Linux aarch64 (Pi 5).

After installing, on the robot itself, **start** the launcher (runs an interactive setup the
first time — login, project, robot ID):

```bash
mecha10-launcher start
```

## Robot Setup & Diagnostic Tools

Clone the repo, then run any tool below from the repo root:

```bash
git clone https://github.com/mecha-industries/user-tools.git && cd user-tools
```

A fresh Raspberry Pi OS install may need `sudo apt install -y git` first.

| Tool | Example command | Description |
|------|------------------|-------------|
| `first-boot` | `sudo bash scripts/tools/robot/first-boot.sh my-robot-01` | Full first-time provisioning of a fresh Raspberry Pi OS install |
| `robot-info` | `python3 scripts/tools/robot/robot_info.py` | Read-only system/hardware report, never drives any hardware |
| `find-port` | `python3 scripts/tools/robot/find_port.py` | Find which USB serial port a device just landed on |
| `find-cameras` | `python3 scripts/tools/robot/find_cameras.py --modes --measure-fps` | List cameras and save a test image from each; also lists modes with `--modes` and measures frame rate with `--measure-fps` |
| `i2c-test` | `bash scripts/tools/robot/i2c-test.sh` | Scan an I2C bus and report detected devices |
| `imu-test` | `python3 scripts/tools/robot/imu_test.py` | Read live accelerometer/gyro/temperature data from an MPU6050 IMU |
| `gpio-test` | `bash scripts/tools/robot/gpio-test.sh --board viam` | Cycle GPIO motor-control pins for wiring/driver-board debugging |
| `servo-test` | `python3 scripts/tools/robot/servo_test.py` | Sweep a servo through min/mid/max pulse widths over hardware PWM |
| `servo-calibrate` | `python3 scripts/tools/robot/servo_calibrate.py --chip 0 --channel 0` | Interactively find a servo's safe min/max/centre pulse widths |
| `motor-setup` | `python3 scripts/tools/robot/motor_setup.py --board viam` | Finds which motor is on which driver port and which direction it spins, then prints the config |
| `wifi-update` | `bash scripts/tools/robot/wifi-update.sh --mode ssh ...` | Update a robot's wifi over SSH or via a first-boot bootfs job |

Run any tool with `--help` for its full flags and options. **Motor and servo tools (`gpio-test`,
`servo-test`, `servo-calibrate`, `motor-setup`) drive real hardware — lift the robot's wheels off
the ground before running them.**

## Maintainers

Build and publish scripts are in the [mecha10 monorepo](https://github.com/mecha-industries/mecha10).

See [`scripts/README.md`](https://github.com/mecha-industries/mecha10/blob/main/scripts/README.md) in that repository for release instructions.

`scripts/install.sh` and `scripts/install-launcher.sh` are self-contained — no sourced helpers —
because they're served live at `https://mecha.industries/api/install.sh` and
`/api/install-launcher.sh` for `curl | sh`. `.github/workflows/deploy-installers.yml` publishes
them to that API whenever they change on a push to main.
