import importlib.util
import os
import sys
import time
from pathlib import Path

ROBOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_real_write_text = Path.write_text


def _slow_write_text(self, *args, **kwargs):
    if self.name == "enable":
        time.sleep(0.02)
    return _real_write_text(self, *args, **kwargs)


def main():
    script_name = sys.argv[1]
    fake_root = sys.argv[2]
    script_args = sys.argv[3:]

    if os.environ.get("_SLOW_ENABLE_WRITES"):
        Path.write_text = _slow_write_text

    path = os.path.join(ROBOT_DIR, script_name)
    modname = f"_wrapped_{script_name.replace('.', '_')}"
    spec = importlib.util.spec_from_file_location(modname, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[modname] = module
    spec.loader.exec_module(module)

    module.PWM_SYSFS_ROOT = Path(fake_root)
    sys.argv = [path] + script_args
    module.main()


if __name__ == "__main__":
    main()
