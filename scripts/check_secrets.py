"""Pre-commit guard: refuse a commit if a staged file contains a value from the local settings file.

Usage: python scripts/check_secrets.py [--env PATH] FILE...

Prints only the file name and the variable name, never the value. Values shorter than 6
characters, and all-digit values shorter than 8 (a 4-digit PIN would match ordinary numbers),
are not searched. With no settings file (CI), it passes.
"""

import argparse
import sys
from pathlib import Path

MIN_LENGTH = 6
MIN_DIGITS_LENGTH = 8
# Plain settings whose values are ordinary words or paths; every other variable is checked.
NOT_SECRET = frozenset(
    {
        "QP_MODE",
        "QP_DATA_DIR",
        "QP_OWNER_MODE",
        "POLARS_MAX_THREADS",
        "OMP_NUM_THREADS",
        "OPENALGO_HOST",  # local gateway address
        "SMARTAPI_HOST",  # a public Angel One host name
    }
)


def load_values(env_file: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_file.is_file():
        return values
    for line in env_file.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.strip().partition("=")
        value = value.strip().strip("'\"")
        if not sep or name.startswith("#") or name.strip() in NOT_SECRET:
            continue
        too_short = len(value) < MIN_LENGTH or (value.isdigit() and len(value) < MIN_DIGITS_LENGTH)
        if not too_short:
            values[name.strip()] = value
    return values


def find_leaks(files: list[Path], values: dict[str, str]) -> list[str]:
    leaks = []
    for file in files:
        try:
            text = file.read_bytes().decode("utf-8", errors="ignore")
        except OSError:
            continue
        leaks.extend(
            f"{file}: contains the value of {name}" for name, v in values.items() if v in text
        )
    return leaks


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env", type=Path, default=Path(__file__).resolve().parents[1] / ".env")
    parser.add_argument("files", nargs="*", type=Path)
    args = parser.parse_args(argv)
    leaks = find_leaks(args.files, load_values(args.env))
    for leak in leaks:
        print(f"BLOCKED: {leak}", file=sys.stderr)
    return 1 if leaks else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
