"""Portal administration CLI (bootstrap-owner, reset-password) with zero CLI-arg secrets."""
from __future__ import annotations

import argparse
import getpass
import os
import sys

from baoserver.core.config import load_config
from baoserver.portal.auth import AuthService
from baoserver.portal.db import PortalDatabase, PortalError


def _read_password_secure(args: argparse.Namespace) -> str:
    if args.password_env:
        val = os.environ.get(args.password_env, "")
        if not val:
            raise ValueError(f"environment variable {args.password_env!r} is empty or unset")
        return val
    if args.password_stdin:
        raw = sys.stdin.readline()
        return raw.rstrip("\r\n")
    if not sys.stdin.isatty():
        raise ValueError("use --password-env or --password-stdin in non-interactive mode")
    pw1 = getpass.getpass("Password: ")
    pw2 = getpass.getpass("Confirm password: ")
    if pw1 != pw2:
        raise ValueError("passwords do not match")
    return pw1


def _resolve_db_path(args: argparse.Namespace) -> str:
    if args.db:
        return args.db
    if args.config:
        cfg = load_config(args.config, require_config=True)
        return cfg.portal.db_path
    cfg = load_config(None, require_config=False)
    return cfg.portal.db_path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="baoserver.portal.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)

    for cmd_name in ("bootstrap-owner", "reset-password"):
        sp = sub.add_parser(cmd_name)
        sp.add_argument("--config", default=None, help="baoserver.toml path")
        sp.add_argument("--db", default=None, help="explicit portal SQLite db path")
        sp.add_argument("--username", required=True, help="owner username")
        sp.add_argument("--password-env", default="", help="read password from env var name")
        sp.add_argument("--password-stdin", action="store_true", help="read password line from stdin")
        if cmd_name == "bootstrap-owner":
            sp.add_argument(
                "--no-host-quota",
                action="store_true",
                help="create owner without host cmsgw quota entitlement (D-13)",
            )

    args = ap.parse_args(argv)
    db_path = _resolve_db_path(args)
    pw = _read_password_secure(args)

    db = PortalDatabase(db_path)
    try:
        auth = AuthService(db)
        if args.cmd == "bootstrap-owner":
            user = auth.create_user(
                args.username,
                pw,
                role="owner",
                host_quota_entitled=not args.no_host_quota,
            )
            print(f"created owner username={user.username} user_id={user.user_id}")
        else:
            user = auth.reset_password(args.username, pw)
            print(f"password reset and sessions revoked username={user.username} user_id={user.user_id}")
    except PortalError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
