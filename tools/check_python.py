"""Check that a Python interpreter meets requires-python in pyproject.toml.

Runs on the host's python3, whatever its version, so it uses no syntax or module newer than 3.6.
"""

import re
import subprocess
import sys
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"


def minimum(text):
    match = re.search(r'^requires-python\s*=\s*">=\s*(\d+)\.(\d+)"', text, re.M)
    if match is None:
        raise ValueError('pyproject.toml declares no requires-python = ">=X.Y"')
    return int(match.group(1)), int(match.group(2))


def version_of(interpreter):
    result = subprocess.run(
        [interpreter, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
        check=True,
    )
    major, minor = result.stdout.strip().split(".")
    return int(major), int(minor)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    interpreter = args[0] if args else sys.executable
    need = minimum(PYPROJECT.read_text(encoding="utf-8"))
    try:
        have = version_of(interpreter)
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        print("Could not run {}: {}".format(interpreter, error))
        return 1
    if have < need:
        print(
            "{} is Python {}.{}; podcastify needs {}.{} or newer (requires-python in pyproject.toml).".format(
                interpreter, have[0], have[1], need[0], need[1]
            )
        )
        return 1
    print("{}: Python {}.{} (needs {}.{} or newer)".format(interpreter, have[0], have[1], need[0], need[1]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
