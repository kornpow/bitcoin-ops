#!/usr/bin/env python3
"""Refresh public P2P discovery and probe quality every six hours."""

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main():
    # Discovery and probing are run once during deployment; renew before TTL.
    time.sleep(6 * 3600)
    while True:
        for script, args in [
            ("discover_testnet4_peers.py", []),
            ("probe_testnet4_peers.py", ["--limit", "256"]),
        ]:
            try:
                subprocess.run(
                    [sys.executable, "-u", str(ROOT / script), *args],
                    cwd=ROOT,
                    check=True,
                    timeout=600,
                )
            except (subprocess.SubprocessError, OSError) as exc:
                print(f"Peer refresh failed: {exc}", flush=True)
        time.sleep(6 * 3600)


if __name__ == "__main__":
    main()
