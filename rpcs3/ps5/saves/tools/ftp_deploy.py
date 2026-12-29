#!/usr/bin/env python3
"""Safe FTP deploy for PS5SX3 on a jailbroken PS5 (ftpsrv, default :2121).

Rules, hard-coded because games must survive:
  * additive staging is the default mode: files go under a NEW folder
    (default <app>/saves-feature/); nothing remote is ever deleted
    (this script contains no DELE/RMD at all);
  * remote paths containing games/ or dev_hdd0/ or savedata/ components
    are refused outright;
  * uploads land as <name>.part, size-verified, then renamed into place;
  * --eboot mode replaces eboot.bin only after downloading a timestamped
    backup copy to --backup-dir AND uploading a remote .bak copy;
  * dry-run (default) connects, lists, and prints the plan - no writes.
    Pass --execute to write.

Console defaults from the live box: ftpsrv anonymous login on
192.168.18.13:2121, app dir /data/homebrew/PPSA99303-1.0.zip-app/.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from ftplib import FTP
from pathlib import Path

DENY_PARTS = {"games", "dev_hdd0", "savedata", "dev_hdd1"}


def check_remote_ok(remote: str):
    parts = {p.lower() for p in Path(remote).parts}
    if parts & DENY_PARTS:
        raise SystemExit(f"refusing remote path with protected component: {remote}")
    if not remote.startswith("/data/homebrew/"):
        raise SystemExit(f"refusing remote path outside /data/homebrew/: {remote}")


def remote_size(ftp: FTP, path: str):
    try:
        return ftp.size(path)
    except Exception:
        return None


def ensure_dir(ftp: FTP, remote: str, execute: bool, log: list):
    parts = [p for p in remote.split("/") if p]
    cur = ""
    for part in parts:
        cur += "/" + part
        try:
            ftp.cwd(cur)
        except Exception:
            log.append(f"mkdir {cur}")
            if execute:
                ftp.mkd(cur)
            ftp.cwd(cur) if execute else None


def upload_part_then_rename(ftp: FTP, local: Path, remote: str, execute: bool, log: list):
    part = remote + ".part"
    size = local.stat().st_size
    log.append(f"upload {local} ({size} B) -> {part} then rename -> {remote}")
    if not execute:
        return
    with open(local, "rb") as f:
        ftp.storbinary(f"STOR {part}", f)
    got = remote_size(ftp, part)
    if got != size:
        raise SystemExit(f"size verify failed for {part}: remote {got} != local {size}")
    try:
        ftp.rename(part, remote)
    except Exception:
        # ftpsrv may refuse rename-over: move the old file aside first,
        # rename the new one in, and say exactly what happened.
        bak = remote + ".bak-ftpdeploy"
        ftp.rename(remote, bak)
        log.append(f"rename-over refused; moved existing -> {bak}")
        ftp.rename(part, remote)


def main(argv=None):
    p = argparse.ArgumentParser(description="Safe FTP deploy to a PS5SX3 install (never deletes games)")
    p.add_argument("--host", default="192.168.18.13")
    p.add_argument("--port", type=int, default=2121)
    p.add_argument("--user", default="anonymous")
    p.add_argument("--password", default="anonymous@")
    p.add_argument("--app-dir", default="/data/homebrew/PPSA99303-1.0.zip-app")
    p.add_argument("--local-dir", help="folder to stage under <app-dir>/saves-feature/")
    p.add_argument("--remote-subdir", default="saves-feature")
    p.add_argument("--eboot", help="new eboot.bin to deploy (backup taken first)")
    p.add_argument("--backup-dir", default="evidence/ftp-backups")
    p.add_argument("--execute", action="store_true", help="actually write (default: dry-run listing + plan)")
    p.add_argument("--log-out")
    args = p.parse_args(argv)

    if not args.local_dir and not args.eboot:
        p.error("give --local-dir and/or --eboot")

    log: list[str] = []
    ftp = FTP()
    ftp.connect(args.host, args.port, timeout=20)
    ftp.login(args.user, args.password)
    log.append(f"connected {args.host}:{args.port} as {args.user}; pwd={ftp.pwd()}")

    # The app dir must exist and look like PS5SX3 before anything else.
    listing = ftp.nlst(args.app_dir)
    log.append(f"{args.app_dir}: {listing}")
    if "eboot.bin" not in [x.rsplit('/', 1)[-1] for x in listing]:
        raise SystemExit(f"{args.app_dir} has no eboot.bin - not a PS5SX3 app dir, aborting")

    if args.eboot:
        remote_eboot = args.app_dir.rstrip("/") + "/eboot.bin"
        check_remote_ok(remote_eboot)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        local_bak = Path(args.backup_dir) / f"eboot.bin.{stamp}.bak"
        if args.execute:
            local_bak.parent.mkdir(parents=True, exist_ok=True)
            with open(local_bak, "wb") as f:
                ftp.retrbinary(f"RETR {remote_eboot}", f.write)
            log.append(f"backed up current eboot -> {local_bak} ({local_bak.stat().st_size} B)")
            with open(local_bak, "rb") as f:
                ftp.storbinary(f"STOR {remote_eboot}.bak-{stamp}", f)
            log.append(f"uploaded remote backup -> {remote_eboot}.bak-{stamp}")
        else:
            log.append(f"[dry-run] would back up {remote_eboot} -> {local_bak} and {remote_eboot}.bak-{stamp}")
        upload_part_then_rename(ftp, Path(args.eboot), remote_eboot, args.execute, log)

    if args.local_dir:
        local_root = Path(args.local_dir)
        remote_root = args.app_dir.rstrip("/") + "/" + args.remote_subdir.strip("/")
        check_remote_ok(remote_root)
        ensure_dir(ftp, remote_root, args.execute, log)
        for f in sorted(local_root.rglob("*")):
            if f.is_file():
                rel = f.relative_to(local_root).as_posix()
                dest = remote_root + "/" + rel
                check_remote_ok(dest)
                if "/" in rel:
                    ensure_dir(ftp, dest.rsplit("/", 1)[0], args.execute, log)
                upload_part_then_rename(ftp, f, dest, args.execute, log)

    ftp.quit()
    report = {"host": args.host, "execute": args.execute, "log": log}
    print(json.dumps(report, indent=2))
    if args.log_out:
        Path(args.log_out).write_text(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
