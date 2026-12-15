"""Read-only NTP sampling for prepared testnet4 block relay timing."""

import concurrent.futures
import json
import socket
import struct
import time
from pathlib import Path

EPOCH = 2_208_988_800
ROOT = Path(__file__).resolve().parent


def ntp_stamp(value):
    seconds = int(value)
    return struct.pack("!II", seconds + EPOCH, int((value - seconds) * 2**32))


def from_stamp(data):
    seconds, fraction = struct.unpack("!II", data)
    return seconds - EPOCH + fraction / 2**32


def sample(address):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(2)
        packet = bytearray(48)
        packet[0] = 0x23
        before = time.time()
        packet[40:48] = ntp_stamp(before)
        sock.sendto(packet, (address, 123))
        response, _ = sock.recvfrom(512)
        after = time.time()
        if (
            len(response) < 48
            or response[0] & 7 != 4
            or response[0] >> 6 == 3
            or not 0 < response[1] < 16
        ):
            raise ValueError("Invalid or unsynchronized NTP response")
        if response[24:32] != packet[40:48]:
            raise ValueError("NTP response did not match request")
        received = from_stamp(response[32:40])
        sent = from_stamp(response[40:48])
        delay = (after - before) - (sent - received)
        if delay < 0 or delay > 2:
            raise ValueError("Invalid NTP roundtrip")
        return {
            "server": address,
            "offset": ((received - before) + (sent - after)) / 2,
            "delay": delay,
            "checked_at": after,
        }


def calibrate(cached_only=False):
    addresses = []
    if cached_only:
        cached = json.loads((ROOT / "logs/ntp-offset.json").read_text())
        addresses = [
            sample["server"]
            for sample in sorted(cached["samples"], key=lambda sample: sample["delay"])[
                :5
            ]
        ]
    else:
        for host in (
            "time.cloudflare.com",
            "time.google.com",
            "time.apple.com",
            "pool.ntp.org",
        ):
            try:
                addresses += [
                    item[4][0]
                    for item in socket.getaddrinfo(
                        host, 123, socket.AF_INET, socket.SOCK_DGRAM
                    )
                ][:3]
            except OSError:
                continue
    samples = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        futures = {
            pool.submit(sample, address): address
            for address in dict.fromkeys(addresses)
        }
        for future in concurrent.futures.as_completed(futures):
            try:
                result = future.result()
                samples.append(result)
                print(json.dumps(result), flush=True)
            except Exception:
                continue
    if not samples:
        raise RuntimeError("No valid NTP samples")
    best = min(samples, key=lambda result: result["delay"])
    if abs(best["offset"]) > 5:
        raise RuntimeError(
            "NTP clock offset exceeds five seconds; refusing calibration"
        )
    output = {**best, "samples": samples}
    path = ROOT / "logs/ntp-offset.json"
    path.parent.mkdir(exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(output, indent=2) + "\n")
    temporary.replace(path)
    return output


def relay_offset():
    try:
        result = json.loads((ROOT / "logs/ntp-offset.json").read_text())
        if (
            0 <= time.time() - result["checked_at"] <= 1800
            and abs(result["offset"]) <= 5
        ):
            return float(result["offset"])
    except (OSError, ValueError, KeyError):
        pass
    return 0.0


def relay_send_time(deadline, rtt, arrival_margin=0.0, offset=None):
    if offset is None:
        offset = relay_offset()
    return deadline - offset - min(rtt / 2, 0.5) + arrival_margin


if __name__ == "__main__":
    print("Selected timing:", json.dumps(calibrate()), flush=True)
