#!/usr/bin/env python3
"""Encrypted backups of the gateway's database and the monthly restore drill (architecture §K).

    python scripts/backup.py backup --db var/dev.db     # make backup: online copy, AES-256-GCM, keep 14
    python scripts/backup.py drill                      # make restore-drill: newest backup, log in results/
    python scripts/backup.py list                       # the backups and their recorded row counts

Only the gateway's content-free records are backed up (request checkpoints, span counts, egress
records, the hash-chained audit log). The vault and uploads are not, by design. Backups go to
var/backups; the key is var/keys/backup.key, created with mode 0600 on first use; keep a copy of it
offline, apart from the backups. See secure_hermes/backup.py.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from secure_hermes.backup import (  # noqa: E402
    BACKUPS_DIR,
    KEEP,
    KEY_PATH,
    BackupError,
    backups,
    create_backup,
    drill_log,
    read_header,
    restore_drill,
)

BACKUPS = BACKUPS_DIR
KEY = KEY_PATH


def _default_db() -> Path:
    return Path(os.environ.get("SH_DB_PATH") or ROOT / "var" / "secure_hermes.db")


def cmd_backup(args) -> int:
    path = create_backup(Path(args.db), Path(args.out), Path(args.key), keep=args.keep)
    h = read_header(path)
    counts = ", ".join(f"{t} {n}" for t, n in h["counts"].items())
    print(f"backup {path.name}: {h['bytes']} bytes in {h['backup_ms']} ms; {counts}")
    print(f"kept {len(backups(Path(args.out)))} (newest {args.keep}) in {Path(args.out)}")
    return 0


def cmd_drill(args) -> int:
    found = [Path(args.file)] if args.file else backups(Path(args.out))
    if not found:
        print("no backup to drill: run `make backup` first")
        return 1
    report = restore_drill(found[-1], Path(args.key))
    now = datetime.now(UTC)
    text = drill_log(report, now)
    log = Path(args.log) if args.log else ROOT / "results" / f"restore-drill-{now.date().isoformat()}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(text, encoding="utf-8")
    print(text, end="")
    print(f"log written: {log.relative_to(ROOT) if log.is_relative_to(ROOT) else log}")
    return 0 if report["passed"] else 1


def cmd_list(args) -> int:
    for path in backups(Path(args.out)):
        h = read_header(path)
        print(f"{path.name}  {h['created_at']}  {h['bytes']} bytes  {h['counts']}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(BACKUPS), help="backup folder (default var/backups)")
    ap.add_argument("--key", default=str(KEY), help="AES-256 key file (default var/keys/backup.key)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backup", help="back up the gateway's database")
    b.add_argument("--db", default=str(_default_db()), help="the gateway's database (default SH_DB_PATH)")
    b.add_argument("--keep", type=int, default=KEEP, help=f"backups kept (default {KEEP})")
    d = sub.add_parser("drill", help="restore the newest backup into a temporary folder and check it")
    d.add_argument("--file", help="a backup file (default: the newest)")
    d.add_argument("--log", help="log file (default results/restore-drill-<date>.log)")
    sub.add_parser("list", help="list the backups")
    args = ap.parse_args()
    try:
        return {"backup": cmd_backup, "drill": cmd_drill, "list": cmd_list}[args.cmd](args)
    except BackupError as exc:
        print(f"backup: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
