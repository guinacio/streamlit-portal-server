"""Starts the real portal with sample people and apps, to look at it or take screenshots.

    python tests/demo.py <data folder> [first port]

The people, apps and past health results are made up. The portal is the real one. One
sample app is reported as open to the network without really opening a port, so that the
warning can be seen safely.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from streamlit_portal.config import Config
from streamlit_portal.core import apps, groups, health, settings, users
from streamlit_portal.core.db import Database
from streamlit_portal.run import run
from streamlit_portal.watch import exposure

PASSWORD = "plum tractor violin 42"
SAMPLES = Path(__file__).parent.parent / "examples"
DAY = 86400


def page(port: int, title: str, wait: float = 0) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            time.sleep(wait)
            body = f"<!doctype html><title>{title}</title><h1>{title}</h1>".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def fill(db: Database, config: Config, first: int) -> None:
    admin = users.create_first_admin(db, "marina", "Marina Duarte", PASSWORD)
    settings.set_own_ports(db, {config.port}, config.app_ports)
    made = {n: groups.create(db, admin, n, c).id for n, c in (
        ("Finance", "green"), ("Operations", "orange"), ("Support", "violet"), ("Data", "blue"))}
    for name, full, member_of in (
        ("rui", "Rui Tavares", ["Operations"]), ("helena", "Helena Prado", ["Finance", "Data"]),
        ("tomas", "Tomas Lind", ["Support"]),
    ):
        user, _ = users.create(db, admin, username=name, full_name=full,
                               group_ids=[made[g] for g in member_of])
        with db.write() as conn:
            conn.execute("UPDATE users SET must_change_password = 0, password_hash = "
                         "(SELECT password_hash FROM users WHERE id = ?) WHERE id = ?",
                         (admin.id, user.id))
    now = time.time()
    samples = (
        ("Sales forecast", "streamlit", "Twelve-week revenue outlook by region", "Finance", 84),
        ("Invoice checker", "web", "Match supplier PDFs against purchase orders", "Finance", 126),
        ("Price simulator", "streamlit", "Test margin effects before a price change", "Finance",
         91),
        ("Warehouse stock", "web", "Live stock levels and reorder points", "Operations", 73),
        ("Shift planner", "web", "Weekly rota for the three depots", "Operations", 58),
        ("Ticket triage", "web", "Sort new tickets by topic and urgency", "Support", 1800),
        ("Churn notebook", "web", "Which accounts are cooling off, and why", "Data", 112),
        ("Data quality", "web", "Nightly checks on the warehouse tables", "Data", 95),
    )
    for number, (name, framework, text, group, usual) in enumerate(samples):
        app = apps.create(db, admin, name=name, target_port=first + number, description=text,
                          framework=framework, category=group, group_ids=[made[group]])
        for step in range(47, 0, -1):
            wobble = 1 + ((step * 37 + number * 11) % 23) / 40
            bad = name == "Data quality" and step < 5
            slow = name == "Ticket triage" and step < 10
            latency = int((usual if slow or usual < 1000 else 140) * wobble)
            health.record(
                db, app.id, "offline" if bad else "slow" if slow else "running",
                None if bad else latency, now - step * health.BUCKET,
            )


def main() -> None:
    folder, base = Path(sys.argv[1]).resolve(), int(sys.argv[2]) if len(sys.argv) > 2 else 28500
    first = base + 40
    config = Config(folder, listen="127.0.0.1", port=base, first_app_port=base + 1,
                    app_port_count=20, scan_ports=f"{first}-{first + 20}")
    processes = [
        subprocess.Popen([
            sys.executable, "-m", "streamlit", "run", str(SAMPLES / file),
            "--server.address=127.0.0.1", f"--server.port={first + offset}",
            "--server.headless=true", "--browser.gatherUsageStats=false",
            "--server.fileWatcherType=none",
        ], stdout=subprocess.DEVNULL)
        for file, offset in (("sales_forecast.py", 0), ("price_simulator.py", 2))
    ]
    names = {1: "Invoice checker", 3: "Warehouse stock", 4: "Shift planner", 6: "Churn notebook"}
    for offset, name in names.items():
        page(first + offset, name)
    page(first + 5, "Ticket triage", wait=1.8)
    page(first + 9, "Fraud rules")

    real = exposure._connections
    exposure._connections = lambda: [
        ("0.0.0.0" if port == first + 5 else ip, port, pid) for ip, port, pid in real()
    ]
    db = Database(config.database)
    db.migrate()
    if not users.any_exist(db):
        fill(db, config, first)
    try:
        asyncio.run(run(config, lambda text: print(text, flush=True)))
    except KeyboardInterrupt:
        pass
    finally:
        for process in processes:
            process.terminate()


if __name__ == "__main__":
    main()
