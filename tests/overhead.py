"""Measures what the gate adds to a request, for the number in the README.

    python tests/overhead.py

The gate and a tiny app run in this process, so this shows the cost per request on an
idle machine, not how many people the gate can serve.
"""

from __future__ import annotations

import statistics
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from servers import Recorder, RunningGate, serve
from websockets.sync.client import connect

ROUNDS = 500


def timed(ask: Callable[[], object]) -> str:
    for _ in range(50):
        ask()
    took = []
    for _ in range(ROUNDS):
        started = time.perf_counter()
        ask()
        took.append((time.perf_counter() - started) * 1000)
    took.sort()
    return f"median {statistics.median(took):.2f} ms, 95% under {took[int(ROUNDS * .95)]:.2f} ms"


def main() -> None:
    app = Recorder()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, serve(app) as port:
        gate = RunningGate(Path(folder), 1)
        gate.start()
        try:
            behind = gate.app(port, everyone=True)
            token = gate.token(gate.member())
            direct, public = f"http://127.0.0.1:{port}", f"http://127.0.0.1:{behind.public_port}"
            for name, url in (("directly", direct), ("through the gate", public)):
                with gate.client(token) as client:
                    print(f"HTTP {name}: {timed(lambda c=client, u=url: c.get(u))}")
                with connect(
                    url.replace("http", "ws") + "/ws", origin=url, proxy=None,  # type: ignore[arg-type]
                    additional_headers={"Cookie": f"portal_session={token}"},
                ) as conn:
                    def echo(conn=conn) -> None:
                        conn.send("x" * 1000)
                        conn.recv()

                    print(f"WebSocket message and answer {name}: {timed(echo)}")
        finally:
            gate.stop()


if __name__ == "__main__":
    main()
