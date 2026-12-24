import os
import stat

GPIODETECT_V1 = """#!/usr/bin/env bash
if [ "$1" = "--version" ]; then
  echo "gpiodetect (libgpiod) 1.6.3"
  exit 0
fi
echo "gpiochip0 [pinctrl-bcm2711] (58 lines)"
"""

GPIODETECT_V2 = """#!/usr/bin/env bash
if [ "$1" = "--version" ]; then
  echo "gpiodetect (libgpiod) 2.1.1"
  exit 0
fi
echo "gpiochip0 [pinctrl-rp1] (54 lines)"
"""

GPIOGET_V1 = """#!/usr/bin/env bash
if [ "$1" = "-c" ]; then
  echo "v1 fake gpioget: unexpected -c flag" >&2
  exit 1
fi
echo "gpioget $*" >> "$GPIO_FAKE_LOG"
echo 0
"""

GPIOGET_V2 = """#!/usr/bin/env bash
if [ "$1" != "-c" ]; then
  echo "v2 fake gpioget: expected -c flag" >&2
  exit 1
fi
echo "gpioget $*" >> "$GPIO_FAKE_LOG"
echo 0
"""

GPIOSET_V1 = """#!/usr/bin/env bash
if [ "$1" = "-c" ]; then
  echo "v1 fake gpioset: unexpected -c flag" >&2
  exit 1
fi
if [ "$1" != "--mode=signal" ]; then
  echo "v1 fake gpioset: expected --mode=signal" >&2
  exit 1
fi
shift 2
echo "gpioset $*" >> "$GPIO_FAKE_LOG"
if [ -n "${GPIO_FAKE_DIE:-}" ]; then
  exit 7
fi
trap 'exit 0' TERM
while true; do sleep 0.1; done
"""

GPIOSET_V2 = """#!/usr/bin/env bash
if [ "$1" != "-c" ]; then
  echo "v2 fake gpioset: expected -c flag" >&2
  exit 1
fi
shift 2
echo "gpioset $*" >> "$GPIO_FAKE_LOG"
if [ -n "${GPIO_FAKE_DIE:-}" ]; then
  exit 7
fi
trap 'exit 0' TERM
while true; do sleep 0.1; done
"""

FAKES = {
    1: {"gpiodetect": GPIODETECT_V1, "gpioget": GPIOGET_V1, "gpioset": GPIOSET_V1},
    2: {"gpiodetect": GPIODETECT_V2, "gpioget": GPIOGET_V2, "gpioset": GPIOSET_V2},
}


def install_fakes(bin_dir, version):
    for name, content in FAKES[version].items():
        path = os.path.join(bin_dir, name)
        with open(path, "w") as f:
            f.write(content)
        st = os.stat(path)
        os.chmod(path, st.st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
