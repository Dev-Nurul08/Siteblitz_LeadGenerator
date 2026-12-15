"""
Owner account for the dashboard sign-in (backend/app/auth.py).

    python -m backend.app.auth_cli status
    python -m backend.app.auth_cli init [--username owner]      first run: generates a password into FIRST-PASSWORD.txt
    python -m backend.app.auth_cli set-password [--generate]     asks twice (hidden), or generates one into the file

The account file and the password file live in AUTH_DIR (default %LOCALAPPDATA%\\SiteBlitzLeadGen), never in the
repository. The password is never printed: a generated one only goes into FIRST-PASSWORD.txt. Setting a password
signs every browser out. Exit codes: 0 done, 1 refused (account exists / passwords differ / too short).
"""

from __future__ import annotations

import argparse
import getpass
import sys
from datetime import datetime
from pathlib import Path

from backend.app.auth import FIRST_PASSWORD_FILE, OwnerStore, default_auth_dir, generate_password

DEFAULT_USERNAME = "owner"


def _write_password_file(directory: Path, username: str, password: str, url_hint: str) -> Path:
    path = directory / FIRST_PASSWORD_FILE
    path.write_text(
        "SiteBlitz Lead Generator - dashboard sign-in\n"
        f"Written {datetime.now().strftime('%Y-%m-%d %H:%M')} by backend.app.auth_cli\n\n"
        f"ID:       {username}\n"
        f"Password: {password}\n\n"
        f"Address:  {url_hint}\n\n"
        "Save it in your password manager, then delete this file.\n"
        "New password: .venv\\Scripts\\python.exe -m backend.app.auth_cli set-password\n",
        encoding="utf-8",
    )
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.app.auth_cli", description=__doc__.split("\n\n")[0])
    parser.add_argument("--dir", help="account folder (default AUTH_DIR or %%LOCALAPPDATA%%\\SiteBlitzLeadGen)")
    parser.add_argument("--url", default="http://desktop-ejj0kne-1.tail753754.ts.net:8730/",
                        help="address written into the password file")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="show whether the account exists (never the password)")
    p_init = sub.add_parser("init", help="create the account with a generated password (once)")
    p_init.add_argument("--username", default=DEFAULT_USERNAME)
    p_set = sub.add_parser("set-password", help="set a new password (signs every browser out)")
    p_set.add_argument("--username", help="also change the ID")
    p_set.add_argument("--generate", action="store_true", help="generate it into FIRST-PASSWORD.txt instead of asking")
    args = parser.parse_args(argv)

    if args.dir:
        directory = Path(args.dir)
    else:
        from backend.app.config import get_settings

        directory = Path(get_settings().AUTH_DIR or default_auth_dir())
    store = OwnerStore(directory)
    owner = store.load()

    if args.command == "status":
        if owner is None:
            print(f"No account yet in {directory}. Create it: python -m backend.app.auth_cli init")
        else:
            print(f"Account ID '{owner.username}' in {store.path}")
        return 0

    if args.command == "init":
        if owner is not None:
            print(f"An account already exists ({store.path}); nothing changed. Use set-password to change it.")
            return 0
        password = generate_password()
        store.save(args.username, password)
        path = _write_password_file(directory, args.username, password, args.url)
        print(f"Account '{args.username}' created. The password is in {path}")
        return 0

    # set-password
    username = args.username or (owner.username if owner else DEFAULT_USERNAME)
    if args.generate:
        password = generate_password()
        store.save(username, password)
        print(f"New password for '{username}' written to {_write_password_file(directory, username, password, args.url)}")
        return 0
    first = getpass.getpass("New password (12+ characters): ")
    if first != getpass.getpass("Same password again: "):
        print("The two passwords differ; nothing changed.")
        return 1
    try:
        store.save(username, first)
    except ValueError as exc:
        print(f"{exc}; nothing changed.")
        return 1
    print(f"Password for '{username}' changed; every browser has to sign in again.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
