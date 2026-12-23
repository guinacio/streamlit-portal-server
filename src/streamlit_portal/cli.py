"""The ``streamlit-portal`` command."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import sys

from . import __version__
from .config import Config, load
from .core import users
from .core.db import Database
from .core.errors import PortalError


def _say(text: str) -> None:
    print(text, flush=True)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="streamlit-portal",
        description="Puts a login in front of the web apps on this machine.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--data-dir", help="folder for the database, images and portal.toml")
    commands = parser.add_subparsers(dest="command")
    start = commands.add_parser("start", help="start the portal (this is the default)")
    for target in (parser, start):
        target.add_argument("--port", type=int, help="port of the portal (default 8500)")
        target.add_argument("--listen", help="address to listen on (default 0.0.0.0)")
    reset = commands.add_parser(
        "reset-password", help="print a one-time password for a user and turn the account on"
    )
    reset.add_argument("username")
    return parser


def _reset(config: Config, username: str) -> None:
    if not config.database.is_file():
        raise PortalError(f"There is no portal in {config.data_dir}.")
    db = Database(config.database)
    db.migrate()
    user = users.by_username(db, username)
    if user is None:
        raise PortalError(f"There is no user named {username}.")
    _say(f"One-time password for {user.username}: {users.reset_password(db, None, user.id)}")


def main() -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
    options = vars(_parser().parse_args())
    command = options.pop("command")
    username = options.pop("username", None)
    try:
        config = load(options)
        if command == "reset-password":
            _reset(config, username)
            return 0
        from .run import run

        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(run(config, _say))
        return 0
    except PortalError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
