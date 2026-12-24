# Mecha10 User Tools

[![CI](https://github.com/mecha-industries/user-tools/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/mecha-industries/user-tools/actions/workflows/ci.yml) ![License](https://img.shields.io/badge/license-Unknown-blue) ![Last commit](https://img.shields.io/github/last-commit/mecha-industries/user-tools) ![Top language](https://img.shields.io/github/languages/top/mecha-industries/user-tools)

Public distribution repository for the Mecha10 CLI and Launcher binaries, and for the
robot setup/diagnostic tools used to bring up a new mecha10 robot.

## Install the CLI

Install the Mecha10 CLI on your development machine:

```bash
curl -fsSL https://mecha.industries/api/install.sh | sh
```

Variables go *before* the pipeline, since a variable set before `curl` never reaches the `sh`
on the other end of the pipe:

```bash
MECHA10_VERSION=0.2.4 curl -fsSL https://mecha.industries/api/install.sh | sh
MECHA10_INSTALL_DIR=/usr/local/bin curl -fsSL https://mecha.industries/api/install.sh | sh
MECHA10_API_URL=https://mecha.industries/api curl -fsSL https://mecha.industries/api/install.sh | sh
```

Supported platforms: macOS (Apple Silicon or Intel), Linux (x86_64 or aarch64).

## Install the Launcher

Install the Mecha10 Launcher on your robot/edge device:

```bash
curl -fsSL https://mecha.industries/api/install-launcher.sh | sh
```

Same rule applies — variables go before `curl`:

```bash
MECHA10_VERSION=0.2.4 curl -fsSL https://mecha.industries/api/install-launcher.sh | sh
MECHA10_NO_SERVICE=1 curl -fsSL https://mecha.industries/api/install-launcher.sh | sh
MECHA10_API_URL=https://mecha.industries/api curl -fsSL https://mecha.industries/api/install-launcher.sh | sh
```

To install over SSH instead of running the curl one-liner directly on the robot (requires
`sshpass`: `brew install sshpass` on macOS, `apt install sshpass` on Linux):

```bash
./scripts/install-launcher.sh --mode ssh --host 192.168.1.50 --ssh-password secret123
```

Supported platforms: Linux x86_64, Linux aarch64 (Pi 5).

After installing, on the robot itself:

1. **Login** (device-code flow, works headlessly — no dev machine or `scp` required):
   ```bash
   mecha10 auth login
   ```
2. **Configure** (`~/.mecha10/launcher/config.json`):
   ```json
   {
     "robot_project": {
       "name": "your-project-name",
       "install_dir": "~/mecha10/robots"
     },
     "platform_url": "https://mecha.industries",
     "robot_id": "your-robot-id",
     "auto_update": true
   }
   ```
3. **Start**:
   ```bash
   systemctl --user start mecha10-launcher
   ```

## Robot Setup & Diagnostic Tools

Run any tool below with one command, on a brand-new Pi, Mac, or Linux PC — no clone required:

```bash
curl -fsSL https://raw.githubusercontent.com/mecha-industries/user-tools/main/scripts/run.sh | sh -s -- <tool> [args...]
```

Run `... | sh -s -- list` with no tool name to print this same list from the command line.
Hyphens or underscores and an optional `.py`/`.sh` both work (`find-port`, `find_port`,
`find_port.py` all resolve to the same tool).

| Tool | Example command | Description |
|------|------------------|-------------|
| `first-boot` | `curl -fsSL .../run.sh \| sh -s -- first-boot my-robot-01` | Full first-time provisioning of a fresh Raspberry Pi OS install |
| `robot-info` | `curl -fsSL .../run.sh \| sh -s -- robot-info` | Read-only system/hardware report, never drives any hardware |
| `find-port` | `curl -fsSL .../run.sh \| sh -s -- find-port` | Find which USB serial port a device just landed on |
| `find-cameras` | `curl -fsSL .../run.sh \| sh -s -- find-cameras` | List cameras and save a test image from each |
| `i2c-test` | `curl -fsSL .../run.sh \| sh -s -- i2c-test` | Scan an I2C bus and report detected devices |
| `imu-test` | `curl -fsSL .../run.sh \| sh -s -- imu-test` | Read live accelerometer/gyro/temperature data from an MPU6050 IMU |
| `gpio-test` | `curl -fsSL .../run.sh \| sh -s -- gpio-test --board viam` | Cycle GPIO motor-control pins for wiring/driver-board debugging |
| `servo-test` | `curl -fsSL .../run.sh \| sh -s -- servo-test` | Sweep a servo through min/mid/max pulse widths over hardware PWM |
| `servo-calibrate` | `curl -fsSL .../run.sh \| sh -s -- servo-calibrate --chip 0 --channel 0` | Interactively find a servo's safe min/max/centre pulse widths |
| `wifi-update` | `curl -fsSL .../run.sh \| sh -s -- wifi-update --mode ssh ...` | Update a robot's wifi over SSH or via a first-boot bootfs job |

Run any tool with `--help` for its full flags and options. **Motor and servo tools (`gpio-test`,
`servo-test`, `servo-calibrate`) drive real hardware — lift the robot's wheels off the ground
before running them.**

`MECHA10_TOOLS_REF` selects which branch/tag of this repo `run.sh` downloads tools from
(default `main`).

> `wifi-update` currently sources a shared library file from this repo (`scripts/lib/`) and
> will not run standalone via `run.sh` until a follow-up inlines that dependency into the
> script itself.

## What Gets Downloaded

### CLI

Downloads via the mecha10 downloads API (`${MECHA10_API_URL}/downloads/cli?os=...&arch=...`),
which proxies internal storage — you don't need direct access to that storage:
- the `mecha10` CLI binary archive for your OS/architecture

When you run `mecha10 sim` commands, additional assets are downloaded the same way:
- `mecha10-simulation.tar.gz` - Godot project, robot models, environments

### Launcher

Downloads via the mecha10 downloads API (`${MECHA10_API_URL}/downloads/launcher?arch=...`),
which proxies internal storage — you don't need direct access to that storage:
- the `mecha10-launcher` binary archive for your architecture

### Robot tools

`run.sh` downloads the one tool file you asked for, from this repo at `MECHA10_TOOLS_REF`, into
a private temp directory, and removes it again when the tool exits.

## Maintainers

Build and publish scripts are in the [mecha10 monorepo](https://github.com/mecha-industries/mecha10).

See [`scripts/README.md`](https://github.com/mecha-industries/mecha10/blob/main/scripts/README.md) in that repository for release instructions.
