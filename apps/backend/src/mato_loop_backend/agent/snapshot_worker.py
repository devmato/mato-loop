"""Run as a standalone script without importing the backend or site packages."""

import json
import sys
from difflib import unified_diff


def diff(before: list[str], after: list[str]) -> list[str]:
    return list(unified_diff(before, after, fromfile="previous", tofile="current", n=2))


if __name__ == "__main__":
    for request in sys.stdin.buffer:
        print(json.dumps(diff(*json.loads(request))), flush=True)
