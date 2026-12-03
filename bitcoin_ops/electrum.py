"""Electrum protocol client for broadcasting transactions.

Speaks the Electrum JSON-RPC line protocol over plaintext TCP (Fulcrum /
electrs default port 50001) so transactions can be broadcast to your own
node without any third-party API.
"""

import json
import socket

from .errors import BitcoinOpsError


class ElectrumClient:
    """Minimal Electrum JSON-RPC client over plaintext TCP."""

    def __init__(self, host: str, port: int, timeout: float = 10.0):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._req_id = 0

    @classmethod
    def parse_url(cls, url: str, default_port: int = 50001) -> "ElectrumClient":
        """Parse a HOST[:PORT] string (IPv6 hosts use HOST:PORT with brackets)."""
        host, port = url, default_port
        if url.startswith("["):  # [ipv6]:port
            host, _, rest = url[1:].partition("]")
            if rest.startswith(":"):
                port = int(rest[1:])
        elif ":" in url:
            host, _, port_str = url.rpartition(":")
            if not port_str.isdigit():
                raise BitcoinOpsError(
                    f"Invalid Electrum server address: {url!r} (expected HOST[:PORT])"
                )
            port = int(port_str)
        return cls(host, port)

    def _connect(self) -> socket.socket:
        try:
            return socket.create_connection(
                (self.host, self.port), timeout=self.timeout
            )
        except OSError as exc:
            raise BitcoinOpsError(
                f"Could not connect to Electrum server {self.host}:{self.port}: {exc}"
            ) from exc

    def _read_line(self, sock: socket.socket) -> bytes:
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
        if not buf.strip():
            raise BitcoinOpsError(
                f"Empty response from Electrum server {self.host}:{self.port}"
            )
        return buf.split(b"\n")[0]

    def call(self, method: str, params: list) -> object:
        """Send one JSON-RPC request and return the result.

        Raises BitcoinOpsError on connection problems or JSON-RPC errors.
        """
        sock = self._connect()
        try:
            self._req_id += 1
            request = {
                "jsonrpc": "2.0",
                "id": self._req_id,
                "method": method,
                "params": params,
            }
            sock.sendall((json.dumps(request) + "\n").encode())
            response = json.loads(self._read_line(sock).decode())
        except OSError as exc:
            raise BitcoinOpsError(f"Electrum request {method!r} failed: {exc}") from exc
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise BitcoinOpsError(
                f"Invalid response from Electrum server: {exc}"
            ) from exc
        finally:
            sock.close()

        if "error" in response and response["error"] is not None:
            raise BitcoinOpsError(f"Electrum error ({method}): {response['error']}")
        return response.get("result")

    def server_info(self) -> dict:
        """Return basic server info (version, height) for connectivity checks."""
        version = self.call("server.version", ["bitcoin-ops", "1.4"])
        header = self.call("blockchain.headers.subscribe", [])
        height = header.get("height") if isinstance(header, dict) else header
        return {"version": version, "height": height}

    def estimate_fee(self, blocks: int = 6) -> float | None:
        """Estimate the fee rate in sat/vB for confirmation within `blocks`."""
        try:
            result = self.call("blockchain.estimatefee", [blocks])
            if not isinstance(result, (int, float, str)):
                return None
            btc_per_kb = float(result)
            if btc_per_kb > 0:
                return max(1.0, btc_per_kb * 100_000_000 / 1000)
        except (BitcoinOpsError, TypeError, ValueError):
            pass
        return None

    def broadcast(self, tx_hex: str) -> str:
        """Broadcast a raw transaction; returns the txid on success."""
        result = self.call("blockchain.transaction.broadcast", [tx_hex])
        # Well-behaved servers return the txid; some return an error string
        # as the result instead of raising a JSON-RPC error.
        if isinstance(result, str) and len(result) == 64:
            try:
                bytes.fromhex(result)
                return result
            except ValueError:
                pass
        raise BitcoinOpsError(f"Electrum broadcast failed: {result}")
