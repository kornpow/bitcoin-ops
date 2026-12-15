"""Persistent relay sockets, with one I/O owner per peer and bounded retries."""

import concurrent.futures
import os
import queue
import select
import threading
import time


class PeerSession:
    def __init__(self, address, height, connect, receive, message, observer=None):
        self.address = address
        self.height = height
        self.connect = connect
        self.receive = receive
        self.message = message
        self.observer = observer
        self.jobs = queue.Queue(maxsize=1)
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def submit(self, operation):
        future = concurrent.futures.Future()
        self.jobs.put_nowait((future, operation))
        return future

    def close(self):
        self.stop.set()

    def _fail_pending(self, exc):
        while True:
            try:
                future, _ = self.jobs.get_nowait()
            except queue.Empty:
                return
            if future.set_running_or_notify_cancel():
                future.set_exception(exc)

    def _run(self):
        delay = 1
        while not self.stop.is_set():
            sock = None
            try:
                sock, rtt, _ = self.connect(self.address, self.height)
                sock.settimeout(5)
                self.ready.set()
                print(
                    f"Warm peer ready {self.address}; RTT={rtt * 1000:.1f}ms",
                    flush=True,
                )
                delay = 1
                ping_at = time.monotonic() + 60
                ping = None
                while not self.stop.is_set():
                    try:
                        future, operation = self.jobs.get_nowait()
                    except queue.Empty:
                        future = None
                    if future is not None:
                        if future.set_running_or_notify_cancel():
                            try:
                                future.set_result(operation(sock, rtt))
                            except Exception as exc:
                                future.set_exception(exc)
                                raise
                            # The relay operation reads pong messages itself;
                            # start a new keepalive cycle after it returns.
                            ping = None
                            ping_at = time.monotonic() + 60
                            sock.settimeout(5)
                        continue
                    now = time.monotonic()
                    if ping is not None and now - ping[1] > 15:
                        raise TimeoutError("warm peer ping expired")
                    if ping is None and now >= ping_at:
                        nonce = os.urandom(8)
                        sock.sendall(self.message("ping", nonce))
                        ping = nonce, time.monotonic()
                    if select.select([sock], [], [], 0.1)[0]:
                        command, payload = self.receive(sock)
                        if self.observer is not None:
                            self.observer(self.address, command, payload)
                        if command == "ping":
                            sock.sendall(self.message("pong", payload))
                        elif command == "pong" and ping and payload == ping[0]:
                            rtt = time.monotonic() - ping[1]
                            ping = None
                            ping_at = time.monotonic() + 60
            except Exception as exc:
                print(
                    f"Warm peer disconnected {self.address}: {exc}; retry={delay}s",
                    flush=True,
                )
                self._fail_pending(exc)
            finally:
                self.ready.clear()
                if sock is not None:
                    sock.close()
            self.stop.wait(delay)
            delay = min(delay * 2, 60)
        self._fail_pending(ConnectionError("peer session closed"))


class WarmPeers:
    def __init__(self, connect, receive, message, observer=None):
        self.connect, self.receive, self.message = connect, receive, message
        self.sessions = {}
        self.observer = observer

    def warm(self, addresses, height):
        for address in set(self.sessions) - set(addresses):
            self.sessions.pop(address).close()
        for address in addresses:
            if address not in self.sessions:
                self.sessions[address] = PeerSession(
                    address,
                    height,
                    self.connect,
                    self.receive,
                    self.message,
                    self.observer,
                )
            self.sessions[address].height = height

    def run(self, address, operation):
        future = self.sessions[address].submit(operation)
        try:
            return future.result(timeout=30)
        except concurrent.futures.TimeoutError:
            # A job queued behind a failed connection must never publish later.
            future.cancel()
            raise

    def close(self):
        for session in self.sessions.values():
            session.close()
