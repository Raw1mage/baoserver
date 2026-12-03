"""Portal administration CLI (bootstrap-owner, reset-password, create-invite, init-master-key)."""
from __future__ import annotations

import argparse
import getpass
import os
import sys

from baoserver.core.config import load_config
from baoserver.portal.auth import AuthService
from baoserver.portal.crypto import init_master_key_file
from baoserver.portal.db import PortalAuthError, PortalDatabase, PortalError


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

    sp_inv = sub.add_parser("create-invite")
    sp_inv.add_argument("--config", default=None, help="baoserver.toml path")
    sp_inv.add_argument("--db", default=None, help="explicit portal SQLite db path")
    sp_inv.add_argument("--owner", required=True, help="owner username issuing invite")
    sp_inv.add_argument("--ttl-days", type=int, default=7, help="invite expiry days (1..30)")

    sp_key = sub.add_parser("init-master-key")
    sp_key.add_argument("--out", required=True, help="output file path for 32-byte AES-256-GCM key")

    args = ap.parse_args(argv)
    if args.cmd == "init-master-key":
        try:
            out_path = init_master_key_file(args.out)
            print(f"initialized master key path={out_path} mode=0600")
            return 0
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    db_path = _resolve_db_path(args)
    db = PortalDatabase(db_path)
    try:
        auth = AuthService(db)
        if args.cmd == "create-invite":
            owner = auth.get_user_by_username(args.owner)
            if owner is None or owner.role != "owner":
                raise PortalAuthError("PORTAL_OWNER_REQUIRED", "active owner user not found")
            inv = auth.create_invite(
                created_by_user_id=owner.user_id,
                ttl_s=max(1, int(args.ttl_days)) * 86400,
            )
            print(f"created invite_id={inv['invite_id']} code={inv['code']} expires_at={inv['expires_at']}")
            return 0

        pw = _read_password_secure(args)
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
