"""Runs the UI for the gate: ``python -m streamlit_portal.ui <port> <parent pid>``."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import psutil


def _follow(parent: psutil.Process) -> None:
    """Stop with the gate, even when it was ended without a chance to clean up."""
    while parent.is_running():
        time.sleep(1)
    os._exit(0)


def main() -> None:
    port, parent = int(sys.argv[1]), psutil.Process(int(sys.argv[2]))
    threading.Thread(target=_follow, args=(parent,), daemon=True).start()
    here = Path(__file__).parent
    os.chdir(here)  # Streamlit reads .streamlit/config.toml from here

    from streamlit.web import cli

    cli.main_run([
        str(here / "main.py"),
        "--server.address=127.0.0.1",
        f"--server.port={port}",
        "--server.headless=true",
        "--server.fileWatcherType=none",
        "--server.maxUploadSize=5",
        "--browser.gatherUsageStats=false",
        "--client.toolbarMode=minimal",
        "--client.showErrorDetails=none",
    ])


main()
