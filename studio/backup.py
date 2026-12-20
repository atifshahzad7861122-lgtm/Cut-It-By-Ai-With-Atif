"""Backup and restore for one PeakCut install: the database plus the small state files, in one zip.

Usage (run inside the project, with the same PEAKCUT_DATA as the app):

    python -m studio.backup create [--out DIR] [--with-media]
    python -m studio.backup verify FILE.zip
    python -m studio.backup restore FILE.zip --target NEW_EMPTY_DIR

Safety rules:
- A backup never contains .env, token keys, hermes/, the speech models or the backups folder itself.
- Restore only writes into an empty or new folder. It never overwrites existing user data.
- Restore checks the manifest checksums and the SQLite database before writing anything.
- For PostgreSQL, create needs `pg_dump` on PATH (or run pg_dump inside the db container). The SQL dump is kept in
  the zip as db.sql and is loaded by the owner with psql; restore here does not run it automatically.
- Saved OAuth tokens are encrypted with PEAKCUT_TOKEN_KEY (or PEAKCUT_TOKEN_KEY_FILE). A restore needs the same
  key to read them again.
"""
import argparse
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from . import config

SKIP_DIRS = {"backups", "models", "tmp"}
MEDIA_SUFFIXES = {".mp4", ".mkv", ".webm", ".mov", ".mp3", ".wav", ".m4a", ".jpg", ".jpeg", ".png", ".webp",
                  ".gif", ".webm", ".ttf", ".otf", ".onnx", ".bin", ".pt"}
MAX_MEMBER = 50 * 1024 * 1024
KEEP_SUFFIXES = (".json", ".jsonl", ".txt")


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _db_file() -> Path:
    url = str(getattr(config, "DATABASE_URL", "") or "")
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):])
    return Path(config.DATA_DIR) / "peakcut.db"


def _sqlite_snapshot(path: Path) -> bytes:
    """A consistent copy of a live SQLite database (WAL included), made through SQLite's own backup API."""
    with tempfile.TemporaryDirectory(prefix="peakcut-bk-") as td:
        snap = Path(td) / "snap.db"
        src = sqlite3.connect(str(path))
        dst = sqlite3.connect(str(snap))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        return snap.read_bytes()


def _pg_dump(url: str) -> bytes:
    tool = shutil.which("pg_dump")
    if not tool:
        raise RuntimeError("pg_dump was not found. Install the PostgreSQL client, or run pg_dump inside the db "
                           "container (docker compose exec -T db pg_dump -U peakcut peakcut > backup.sql).")
    conn = url.replace("postgresql+psycopg://", "postgresql://")
    env = dict(os.environ)
    env.setdefault("PGCONNECT_TIMEOUT", "20")
    try:
        proc = subprocess.run([tool, "--no-owner", "--no-privileges", conn], capture_output=True, timeout=900, env=env)
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("pg_dump could not be run. Check that the database is reachable.") from None
    if proc.returncode != 0:
        raise RuntimeError("pg_dump failed. Check that the database is reachable and the user may read it.")
    return proc.stdout


def create(out_dir=None, with_media: bool = False) -> dict:
    """Write one backup zip atomically. Returns its path, size and counts (never any secret)."""
    data = Path(config.DATA_DIR)
    out = Path(out_dir) if out_dir else Path(data) / "backups"
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    archive = out / f"peakcut-backup-{stamp}.zip"
    if archive.exists():
        archive = out / f"peakcut-backup-{stamp}-{secrets.token_hex(3)}.zip"
    members = []
    db_kind = "sqlite"
    url = str(getattr(config, "DATABASE_URL", "") or "")
    if url.startswith("postgresql"):
        db_kind = "postgresql"
        members.append(("db.sql", _pg_dump(url)))
    else:
        dbf = _db_file()
        if dbf.is_file():
            members.append(("db.sqlite", _sqlite_snapshot(dbf)))
    if data.is_dir():
        root_dir = data.resolve()
        for root, dirs, files in os.walk(data):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not (Path(root) == data and d == "logs")]
            for fn in files:
                p = Path(root) / fn
                if p.is_symlink() or not p.is_file():
                    continue
                rel = p.relative_to(data).as_posix()
                suffix = p.suffix.lower()
                if not with_media and suffix not in KEEP_SUFFIXES:
                    continue
                real = p.resolve()
                if not real.is_relative_to(root_dir):
                    continue
                try:
                    if real.stat().st_size > MAX_MEMBER:
                        continue
                    body = real.read_bytes()
                except OSError:
                    continue
                members.append(("data/" + rel, body))
    manifest = {
        "format": 1, "created_at": time.time(), "created_at_text": _iso(time.time()),
        "database": db_kind, "with_media": bool(with_media),
        "files": [{"path": name, "size": len(body), "sha256": _sha256(body)} for name, body in members],
        "notes": "Contains the database and small state files only. Never contains .env, token keys, hermes/, "
                 "speech models or this backups folder. Saved OAuth tokens stay encrypted and need the same "
                 "PEAKCUT_TOKEN_KEY to read after a restore.",
    }
    tmp = archive.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, body in members:
            z.writestr(name, body)
        z.writestr("manifest.json", json.dumps(manifest, indent=1))
    tmp.replace(archive)
    return {"ok": True, "archive": str(archive), "size": archive.stat().st_size, "database": db_kind,
            "files": len(members), "with_media": bool(with_media), "created_at_text": manifest["created_at_text"]}


def verify(archive) -> dict:
    """Check a backup zip without unpacking it over anything: paths, checksums and the SQLite database."""
    path = Path(archive)
    errors = []
    manifest = {}
    if not path.is_file():
        return {"ok": False, "errors": ["Backup file not found: " + str(path)], "manifest": {}}
    try:
        with zipfile.ZipFile(path) as z:
            bad = z.testzip()
            if bad:
                errors.append("Damaged member in the zip: " + str(bad))
            names = z.namelist()
            for n in names:
                parts = Path(n).parts
                if n.startswith(("/", "\\")) or ".." in parts or ":" in n:
                    errors.append("Unsafe path in the zip: " + str(n)[:80])
            if "manifest.json" not in names:
                errors.append("manifest.json is missing.")
            else:
                manifest = json.loads(z.read("manifest.json"))
                listed = {f.get("path") for f in manifest.get("files", [])}
                extra = [n for n in names if n != "manifest.json" and n not in listed]
                if extra:
                    errors.append("The zip has files not listed in its manifest.")
                for item in manifest.get("files", []):
                    name = item.get("path") or ""
                    if name not in names:
                        errors.append("Missing from the zip: " + name)
                        continue
                    body = z.read(name)
                    if len(body) != int(item.get("size", -1)) or _sha256(body) != item.get("sha256"):
                        errors.append("Checksum does not match: " + name)
                if "db.sqlite" in names:
                    with tempfile.TemporaryDirectory(prefix="peakcut-bkv-") as td:
                        snap = Path(td) / "check.db"
                        snap.write_bytes(z.read("db.sqlite"))
                        try:
                            con = sqlite3.connect(str(snap))
                            try:
                                row = con.execute("PRAGMA integrity_check").fetchone()
                            finally:
                                con.close()
                            if not row or str(row[0]).lower() != "ok":
                                errors.append("SQLite integrity check failed.")
                        except sqlite3.DatabaseError:
                            errors.append("The SQLite database in the backup cannot be opened.")
    except zipfile.BadZipFile:
        errors.append("That file is not a readable zip archive.")
    except (OSError, ValueError, KeyError):
        errors.append("The backup manifest cannot be read.")
    return {"ok": not errors, "errors": errors, "manifest": manifest, "archive": str(path)}


def restore(archive, target) -> dict:
    """Restore into a new or empty folder. Existing files in the target are never overwritten."""
    report = verify(archive)
    if not report["ok"]:
        raise ValueError("The backup did not pass verification: " + (report["errors"][0] if report["errors"] else ""))
    dest = Path(target)
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise ValueError("The restore target is not empty. Choose a new or empty folder; PeakCut never overwrites "
                         "existing user data.")
    dest.mkdir(parents=True, exist_ok=True)
    manifest = report["manifest"]
    written = []
    with zipfile.ZipFile(Path(archive)) as z:
        for item in manifest.get("files", []):
            name = item["path"]
            body = z.read(name)
            if name == "db.sqlite":
                out = dest / "peakcut.db"
            elif name == "db.sql":
                out = dest / "db.sql"
            elif name.startswith("data/"):
                rel = Path(name[len("data/"):])
                if rel.is_absolute() or ".." in rel.parts:
                    raise ValueError("Unsafe path in backup: " + name)
                out = dest.joinpath(*rel.parts)
            else:
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(body)
            written.append(str(out.relative_to(dest)))
    notes = ["PeakCut restore folder", _iso(time.time()), ""]
    if "peakcut.db" in written:
        notes.append("1. Stop PeakCut. 2. Point PEAKCUT_DATA at this folder (or copy peakcut.db to your data folder "
                     "after making a fresh backup). 3. Start PeakCut.")
    if "db.sql" in written:
        notes.append("PostgreSQL dump is in db.sql. Load it into an EMPTY database with psql, for example:")
        notes.append("  docker compose exec -T db psql -U peakcut -d peakcut < db.sql")
        notes.append("Then start PeakCut with the same DATABASE_URL.")
    notes.append("Keep PEAKCUT_TOKEN_KEY / PEAKCUT_TOKEN_KEY_FILE the same, or connected accounts must be reconnected.")
    (dest / "RESTORE_NOTES.txt").write_text("\n".join(notes) + "\n", encoding="utf-8")
    return {"ok": True, "target": str(dest), "files_restored": len(written), "manifest": manifest}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m studio.backup", description="PeakCut backup and restore")
    sub = parser.add_subparsers(dest="cmd")
    c = sub.add_parser("create", help="make a backup zip")
    c.add_argument("--out", default="", help="folder for the backup zip (default: DATA_DIR/backups)")
    c.add_argument("--with-media", action="store_true", help="also include videos, images and other media")
    v = sub.add_parser("verify", help="check a backup zip")
    v.add_argument("archive")
    r = sub.add_parser("restore", help="restore a backup zip into a new or empty folder")
    r.add_argument("archive")
    r.add_argument("--target", required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "create":
            out = create(args.out or None, with_media=bool(args.with_media))
        elif args.cmd == "verify":
            out = verify(args.archive)
        elif args.cmd == "restore":
            out = restore(args.archive, args.target)
        else:
            parser.print_help()
            return 2
    except (ValueError, RuntimeError, OSError) as e:
        print(json.dumps({"ok": False, "error": str(e)}, indent=1))
        return 1
    print(json.dumps(out, indent=1, default=str))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
