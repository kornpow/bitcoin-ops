"""Record observed announcements and local sends without disk I/O on relay threads."""

import hashlib
import json
import queue
import struct
import threading
import time


def count_prefix(payload):
    if not payload:
        return None
    first = payload[0]
    size = {253: 2, 254: 4, 255: 8}.get(first, 0)
    if not size:
        return first, 1
    if len(payload) < size + 1:
        return None
    value = int.from_bytes(payload[1 : size + 1], "little")
    minimum = {2: 253, 4: 65536, 8: 2**32}[size]
    return (value, size + 1) if value >= minimum else None


def block_events(command, payload):
    if command in ("local_send_start", "local_send_complete") and len(payload) == 80:
        headers = [payload]
    elif command in ("headers", "inv"):
        prefix = count_prefix(payload)
        if prefix is None:
            return []
        count, offset = prefix
        size, limit = (81, 2000) if command == "headers" else (36, 50000)
        if count > limit or len(payload) != offset + count * size:
            return []
        if command == "inv":
            events = []
            for index in range(count):
                record = payload[offset + index * 36 : offset + (index + 1) * 36]
                if struct.unpack("<I", record[:4])[0] & 0x3FFFFFFF == 2:
                    events.append({"hash": record[4:][::-1].hex()})
                    if len(events) == 32:
                        break
            return events
        headers = [
            payload[offset + i * 81 : offset + i * 81 + 80]
            for i in range(min(count, 32))
        ]
        if any(payload[offset + i * 81 + 80] != 0 for i in range(min(count, 32))):
            return []
    else:
        return []
    return [
        {
            "hash": hashlib.sha256(hashlib.sha256(h).digest()).digest()[::-1].hex(),
            "parent": h[4:36][::-1].hex(),
            "block_time": struct.unpack("<I", h[68:72])[0],
            "bits": f"{struct.unpack('<I', h[72:76])[0]:08x}",
        }
        for h in headers
    ]


class RelayEvents:
    def __init__(self, path):
        self.path = path
        self.pending = queue.Queue(maxsize=8192)
        self.dropped = 0
        self.thread = threading.Thread(target=self._write, daemon=True)
        self.thread.start()

    def __call__(self, address, command, payload):
        at, monotonic_ns = time.time(), time.monotonic_ns()
        for event in block_events(command, payload):
            try:
                self.pending.put_nowait(
                    {
                        "peer": address,
                        "event": command,
                        "observed_at": at,
                        "monotonic_ns": monotonic_ns,
                        **event,
                    }
                )
            except queue.Full:
                self.dropped += 1

    def _write(self):
        while True:
            event = self.pending.get()
            try:
                if event is None:
                    return
                with self.path.open("a") as output:
                    output.write(json.dumps(event) + "\n")
            except OSError as exc:
                print(f"Relay event log: {exc}", flush=True)
            finally:
                self.pending.task_done()

    def close(self):
        self.pending.put(None)
        self.thread.join(timeout=5)
