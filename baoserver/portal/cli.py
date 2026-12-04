"""Portal administration CLI (bootstrap-owner, reset-password, create-invite, init-master-key, migrate-host-slot)."""
from __future__ import annotations

import argparse
import getpass
import os
import sys

from baoserver.core.config import check_secret_file, extract_legacy_host_slot, load_config
from baoserver.portal.auth import AuthService
from baoserver.portal.crypto import ByokCrypto, CredentialStore, init_master_key_file
from baoserver.portal.db import (
    PortalAuthError,
    PortalDatabase,
    PortalError,
    PortalForbiddenError,
    PortalValidationError,
    utc_now_iso,
)
from baoserver.portal.devices import DeviceRegistry, clean_devid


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


def migrate_host_slot(
    *,
    db: PortalDatabase,
    config_path: str | None,
    master_key_file: str,
    username: str,
    devid: str,
    label: str = "Host cmsgw Slot",
) -> dict[str, str]:
    """Idempotently migrate host [cmsgw]/[gcp] keys into user's vault & bind box settings."""
    clean_dev = clean_devid(devid)
    if not clean_dev:
        raise PortalValidationError("PORTAL_INVALID_DEVID", f"invalid device id: {devid!r}")
    cfg = load_config(config_path, require_config=bool(config_path), strict_multi_tenant=False)
    legacy = extract_legacy_host_slot(config_path, data=cfg.raw or None)
    csec = legacy.get("cmsgw") or {}
    gsec = legacy.get("gcp") or {}
    tsec = legacy.get("tts") or {}

    base_url = str(csec.get("base_url") or "").strip()
    client_id = str(csec.get("client_id") or "").strip()
    auth_mode = str(csec.get("auth_mode") or "ed25519").strip().lower()
    pinned_acc = str(csec.get("pinned_account_id") or "").strip()
    gcp_project = str(gsec.get("project") or tsec.get("project") or "").strip()
    gcp_location = str(gsec.get("location") or tsec.get("location") or "us-central1").strip()
    if not base_url or not client_id:
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            "legacy [cmsgw] must specify non-empty base_url and client_id",
        )

    pem_text = ""
    bearer_text = ""
    if auth_mode == "ed25519":
        key_file = check_secret_file(str(csec.get("ed25519_key_file") or ""), required=True)
        with open(key_file, encoding="utf-8") as f:
            pem_text = f.read()
    else:
        tok_file = check_secret_file(str(csec.get("token_file") or ""), required=True)
        with open(tok_file, encoding="utf-8") as f:
            bearer_text = f.read().strip()

    crypto = ByokCrypto.from_key_file(master_key_file)
    auth = AuthService(db)
    user = auth.get_user_by_username(username)
    if user is None:
        raise PortalAuthError("PORTAL_USER_NOT_FOUND", f"active user {username!r} not found")

    dev_row = db.fetchone("SELECT devid, owner_user_id FROM devices WHERE devid = ?", (clean_dev,))
    if dev_row is None or not dev_row.get("owner_user_id"):
        raise PortalValidationError("PORTAL_DEVICE_UNBOUND", f"device {clean_dev} is not bound")
    if dev_row["owner_user_id"] != user.user_id:
        raise PortalForbiddenError("PORTAL_TENANT_FORBIDDEN", f"device {clean_dev} belongs to a different user")

    creds = CredentialStore(db, crypto)
    clean_label = (label or "Host cmsgw Slot").strip() or "Host cmsgw Slot"
    existing = db.fetchone(
        "SELECT slot_id FROM user_credentials WHERE user_id = ? AND label = ?",
        (user.user_id, clean_label),
    )
    def_model = (cfg.llm_direct.model or "gemini-3-flash-preview").strip()
    acc_mode = "pinned" if pinned_acc else "gemini_cli_pool"
    if existing is None:
        saved = creds.create_slot(
            user_id=user.user_id,
            provider_kind="cmsgw_relay",
            label=clean_label,
            base_url=base_url,
            default_model=def_model,
            account_mode=acc_mode,
            client_id=client_id,
            auth_mode=auth_mode,
            ed25519_private_key_pem=pem_text,
            bearer_token=bearer_text,
            pinned_account_id=pinned_acc,
            gcp_project=gcp_project,
            gcp_location=gcp_location,
        )
        action = "created"
    else:
        saved = creds.update_slot(
            user_id=user.user_id,
            slot_id=str(existing["slot_id"]),
            base_url=base_url,
            default_model=def_model,
            account_mode=acc_mode,
            client_id=client_id,
            auth_mode=auth_mode,
            ed25519_private_key_pem=pem_text,
            bearer_token=bearer_text,
            pinned_account_id=pinned_acc,
            gcp_project=gcp_project,
            gcp_location=gcp_location,
        )
        action = "updated"

    now_s = utc_now_iso()
    with db.transaction():
        db.execute(
            """
            INSERT INTO device_settings (
                devid, tts_provider, tts_voice, tts_speed, llm_provider, llm_model,
                llm_slot_id, tts_slot_id, updated_at
            )
            VALUES (?, 'slot', 'Kore', 1.0, 'vertex_gemini', ?, ?, ?, ?)
            ON CONFLICT(devid) DO UPDATE SET
                llm_slot_id = excluded.llm_slot_id,
                tts_slot_id = excluded.tts_slot_id,
                tts_provider = 'slot',
                updated_at = excluded.updated_at
            """,
            (clean_dev, def_model, saved.slot_id, saved.slot_id, now_s),
        )
    return {
        "slot_id": saved.slot_id,
        "username": user.username,
        "user_id": user.user_id,
        "devid": clean_dev,
        "action": action,
    }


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

    sp_mig = sub.add_parser("migrate-host-slot")
    sp_mig.add_argument("--config", default=None, help="legacy baoserver.toml path containing [cmsgw]/[gcp]")
    sp_mig.add_argument("--db", default=None, help="explicit portal SQLite db path")
    sp_mig.add_argument("--master-key", default=None, help="override portal-master.key path")
    sp_mig.add_argument("--username", required=True, help="target user username (e.g. raw)")
    sp_mig.add_argument("--devid", required=True, help="target device id (e.g. 000000000000001)")
    sp_mig.add_argument("--label", default="Host cmsgw Slot", help="vault slot label")

    args = ap.parse_args(argv)
    if args.cmd == "init-master-key":
        try:
            out_path = init_master_key_file(args.out)
            print(f"initialized master key path={out_path} mode=0600")
            return 0
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    if args.cmd == "migrate-host-slot":
        cfg = load_config(args.config, require_config=bool(args.config), strict_multi_tenant=False)
        db_path = args.db or cfg.portal.db_path
        db = PortalDatabase(db_path)
        try:
            res = migrate_host_slot(
                db=db,
                config_path=args.config or cfg.config_path or None,
                master_key_file=args.master_key or cfg.portal.master_key_file,
                username=args.username,
                devid=args.devid,
                label=args.label,
            )
            print(
                f"migrated host slot slot_id={res['slot_id']} username={res['username']} "
                f"devid={res['devid']} action={res['action']}"
            )
            return 0
        except PortalError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        finally:
            db.close()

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
