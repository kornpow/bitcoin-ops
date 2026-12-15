"""Loopback-only mining dashboard. Peer checks require an explicit POST."""

import argparse
import json
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from check_testnet4 import check
from relay_testnet4 import ROOT, rpc

LOG = ROOT / "logs"
guard = threading.Lock()


def running(name, script):
    try:
        pid = int((LOG / f"{name}.pid").read_text())
        command = subprocess.check_output(
            ["ps", "-p", str(pid), "-o", "command="], text=True
        )
        return script in command
    except (ValueError, OSError, subprocess.CalledProcessError):
        return None


def snapshot(address):
    info = rpc("getblockchaininfo")
    if info["chain"] != "testnet4":
        raise ValueError("Wrong chain")
    tips = rpc("getchaintips")
    height = info["blocks"]
    forks = [
        t
        for t in tips
        if t["status"] in ("valid-fork", "valid-headers") and t["height"] >= height
    ]
    try:
        report = json.loads((LOG / "node-wins.json").read_text())
    except (OSError, ValueError):
        report = {}
    now = int(time.time())
    synced = not info["initialblockdownload"] and height == info["headers"]
    fresh = (
        synced
        and report.get("tip_hash") == info["bestblockhash"]
        and all(block["address"] == address for block in report["blocks"])
        and 0 <= now - report.get("checked_at", 0) <= 150
    )
    if rpc("getbestblockhash") != info["bestblockhash"]:
        raise RuntimeError("Changing tip")
    return dict(
        now=now,
        height=height,
        tip=info["bestblockhash"],
        synced=synced,
        peers=len(rpc("getpeerinfo")),
        forks=len(forks),
        miner=running("gpu-miner", "gpu_testnet4.py"),
        relay=running("relay", "relay_testnet4.py"),
        blocks=report["blocks"] if fresh else None,
    )


class Dashboard(BaseHTTPRequestHandler):
    def reply(self, body, mime="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Host") != host:
            return self.send_error(403)
        if self.path == "/":
            return self.reply(
                (ROOT / "mining_dashboard.html").read_bytes(), "text/html"
            )
        if self.path != "/status":
            return self.send_error(404)
        try:
            data = snapshot(args.address)
        except Exception:
            return self.send_error(503)
        self.reply(json.dumps(data).encode())

    def do_POST(self):
        if (
            self.path != "/check"
            or self.headers.get("Host") != host
            or self.headers.get("Origin") != "http://" + host
        ):
            return self.send_error(403)
        if not guard.acquire(False):
            return self.send_error(409)
        try:
            data = check(args.address)
        except Exception:
            return self.send_error(503)
        finally:
            guard.release()
        self.reply(json.dumps(data).encode())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("address")
    args = parser.parse_args()
    host = "127.0.0.1:8765"
    ThreadingHTTPServer(("127.0.0.1", 8765), Dashboard).serve_forever()
