"""Regressions for the SHA-256 constants, padding, byte order, and nonce bounds."""

import hashlib
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GENESIS = bytes.fromhex(
    "01000000"
    + "00" * 32
    + "3ba3edfd7a7b12b27ac72c3e67768f617fc81bc3888a51323a9fb8aa4b1e5e4a"
    + "29ab5f49ffff001d1dac2b7c"
)
TARGET = 0xFFFF << (8 * (0x1D - 3))


@pytest.fixture(scope="module")
def grinder(tmp_path_factory):
    binary = tmp_path_factory.mktemp("miner") / "miner_grind"
    subprocess.run(
        ["cc", "-O3", "-o", str(binary), str(ROOT / "miner_grind.c")], check=True
    )
    return binary


def test_known_bitcoin_header(grinder):
    nonce = int.from_bytes(GENESIS[76:], "little")
    result = subprocess.run(
        [str(grinder), TARGET.to_bytes(32, "little").hex(), str(nonce), "1"],
        input=GENESIS[:76],
        capture_output=True,
        check=True,
    )
    assert int(result.stdout) == nonce
    digest = hashlib.sha256(hashlib.sha256(GENESIS).digest()).digest()
    assert (
        digest[::-1].hex()
        == "000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f"
    )


def test_nonce_range_exhaustion(grinder):
    result = subprocess.run(
        [str(grinder), "00" * 32, "4294967295", "2"],
        input=GENESIS[:76],
        capture_output=True,
    )
    assert result.returncode == 2
    assert result.stdout == b""


def test_metal_known_bitcoin_header(tmp_path):
    import sys

    if sys.platform != "darwin":
        pytest.skip("Metal requires macOS")
    binary = tmp_path / "miner_metal"
    (tmp_path / "miner_grind.metal").write_text(
        (ROOT / "miner_grind.metal").read_text()
    )
    subprocess.run(
        [
            "clang++",
            "-O3",
            "-fobjc-arc",
            "-framework",
            "Foundation",
            "-framework",
            "Metal",
            str(ROOT / "miner_metal.mm"),
            "-o",
            str(binary),
        ],
        check=True,
    )
    result = subprocess.run(
        [str(binary), TARGET.to_bytes(32, "little").hex(), "2083236893", "1"],
        input=GENESIS[:76],
        capture_output=True,
        check=True,
    )
    assert int(result.stdout) == 2083236893
