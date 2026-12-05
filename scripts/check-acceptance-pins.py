"""Validate the sibling revisions and print GitHub Actions step outputs."""

import json
import re
from pathlib import Path


def main():
    path = Path(__file__).with_name("acceptance-revisions.json")
    try:
        pins = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SystemExit(f"{path.name}: {error}") from None

    expected = {"bootleg-core", "bootleg-web", "bootleg-smuggler"}
    if not isinstance(pins, dict) or pins.keys() != expected:
        raise SystemExit(f"{path.name}: expected pins for {', '.join(sorted(expected))}")
    for name, sha in pins.items():
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise SystemExit(f"{path.name}: {name} must be a lowercase 40-digit Git SHA")
    for name, sha in pins.items():
        print(f"{name}={sha}")


if __name__ == "__main__":
    main()
