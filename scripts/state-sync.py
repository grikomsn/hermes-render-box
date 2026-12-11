#!/opt/hermes/.venv/bin/python -I
"""Back up / restore Hermes' /opt/data to S3-compatible object storage.

Render's free plan has no persistent disk: /opt/data is wiped on every
deploy, restart, and spin-down. This script keeps a zip of it in a bucket.

    state-sync.py restore   # at boot, before the gateway starts
    state-sync.py backup    # from the sidecar, on an interval and on SIGTERM

Deliberately stdlib-only and separate from `hermes backup` / `hermes import`:
those load the full Hermes CLI (another ~200 MB Python process), which does
not fit next to a ~450 MB gateway in a 512 MB instance. This script stays
around 20-30 MB. SQLite databases are copied with sqlite3's backup() API so a
live, WAL-mode state.db is snapshotted consistently, the same approach
`hermes backup` uses.

Uploads go through `curl --aws-sigv4` (already in the image), so any S3 API
works: Cloudflare R2, Backblaze B2, AWS S3, MinIO, Tigris, ...

Env vars (all optional; with no bucket configured this is a no-op):
    STATE_S3_ENDPOINT     e.g. https://<account-id>.r2.cloudflarestorage.com
    STATE_S3_BUCKET       bucket name
    STATE_S3_ACCESS_KEY_ID / STATE_S3_SECRET_ACCESS_KEY
    STATE_S3_REGION       default "auto" (R2); e.g. us-east-1 for AWS
    STATE_S3_PREFIX       default "hermes"; object key = <prefix>/latest.zip
    STATE_MAX_MB          refuse to upload archives bigger than this (default 200)

Safety rule: if a restore fails for any reason other than "no backup yet",
the script writes a marker that blocks every backup for the rest of this
boot. A fresh, empty /opt/data must never overwrite a good remote copy.
"""

from __future__ import annotations

import datetime as _dt
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HOME = Path(os.environ.get("HERMES_HOME", "/opt/data"))
RUN_DIR = Path(os.environ.get("RENDER_TOOLS_RUN_DIR", "/tmp/render-tools"))
BLOCK_MARKER = RUN_DIR / "backup-blocked"
LAST_DAILY_MARKER = RUN_DIR / "last-daily"

# Mirrors the exclusions `hermes backup` documents, plus runtime-only files.
EXCLUDE_DIR_NAMES = {
    "checkpoints",
    "browser-profile",
    "browser-profiles",
    "browser_profiles",
    "node_modules",
    "__pycache__",
    ".cache",
    ".npm",
    "lost+found",
    "portal-recovery",
    "backups",
    "state-snapshots",
}
EXCLUDE_ROOT_DIRS = {"logs", "models", "runtimes", "node", "cache"}
EXCLUDE_SUFFIXES = (".db-wal", ".db-shm", ".db-journal", ".lock", ".pid", ".sock", ".tmp")
EXCLUDE_FILES = {"processes.json", "gateway.sock", "gateway.pid"}


def log(msg: str) -> None:
    print(f"[render-tools] state-sync: {msg}", file=sys.stderr, flush=True)


def s3_config() -> dict | None:
    cfg = {
        "endpoint": os.environ.get("STATE_S3_ENDPOINT", "").rstrip("/"),
        "bucket": os.environ.get("STATE_S3_BUCKET", ""),
        "key_id": os.environ.get("STATE_S3_ACCESS_KEY_ID", ""),
        "secret": os.environ.get("STATE_S3_SECRET_ACCESS_KEY", ""),
        "region": os.environ.get("STATE_S3_REGION", "") or "auto",
        "prefix": (os.environ.get("STATE_S3_PREFIX", "") or "hermes").strip("/"),
    }
    required = ("endpoint", "bucket", "key_id", "secret")
    if not any(cfg[k] for k in required):
        return None
    missing = [k for k in required if not cfg[k]]
    if missing:
        log(f"incomplete S3 config (missing {', '.join(missing)}); state sync disabled")
        return None
    return cfg


def _curl(
    cfg: dict, method: str, key: str, *, upload: Path | None = None, download: Path | None = None
) -> int:
    """Run one signed S3 request. Returns the HTTP status (0 on transport error)."""
    url = f"{cfg['endpoint']}/{cfg['bucket']}/{key}"
    cmd = [
        "curl",
        "-sS",
        "--retry",
        "3",
        "--retry-all-errors",
        "--connect-timeout",
        "15",
        "--max-time",
        "300",
        "-o",
        str(download) if download else "/dev/null",
        "-w",
        "%{http_code}",
        "-X",
        method,
        "--aws-sigv4",
        f"aws:amz:{cfg['region']}:s3",
        # Credentials go through a curl config on stdin, never argv, so they
        # don't show up in `ps` for other processes in the container.
        "-K",
        "-",
    ]
    if upload:
        cmd += ["-T", str(upload), "-H", "Content-Type: application/zip"]
    cmd.append(url)
    creds = f"{cfg['key_id']}:{cfg['secret']}".replace("\\", "\\\\").replace('"', '\\"')
    user = f'user = "{creds}"\n'
    try:
        out = subprocess.run(cmd, input=user, capture_output=True, text=True, timeout=1000)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"{method} {key}: {exc}")
        return 0
    try:
        code = int(out.stdout.strip()[-3:])
    except ValueError:
        code = 0
    if out.returncode != 0 and code == 0:
        log(f"{method} {key}: curl exit {out.returncode}: {out.stderr.strip()[:300]}")
    return code


def _excluded(rel: Path, is_dir: bool) -> bool:
    parts = rel.parts
    if parts and parts[0] in EXCLUDE_ROOT_DIRS:
        return True
    if any(p in EXCLUDE_DIR_NAMES for p in (parts if is_dir else parts[:-1])):
        return True
    return not is_dir and (rel.name in EXCLUDE_FILES or rel.name.endswith(EXCLUDE_SUFFIXES))


def build_archive(home: Path, dest: Path) -> tuple[int, list[str]]:
    """Zip `home` into `dest`. Returns (file_count, errors)."""
    errors: list[str] = []
    count = 0
    with (
        tempfile.TemporaryDirectory(dir=dest.parent) as snapdir,
        zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf,
    ):
        for root, dirs, files in os.walk(home, followlinks=False):
            root_path = Path(root)
            rel_root = root_path.relative_to(home)
            dirs[:] = [d for d in dirs if not _excluded(rel_root / d, True)]
            for name in files:
                path = root_path / name
                rel = rel_root / name
                if _excluded(rel, False):
                    continue
                try:
                    st = path.lstat()
                    if not stat.S_ISREG(st.st_mode):
                        continue  # sockets, symlinks, fifos
                    if name.endswith(".db"):
                        snap = Path(snapdir) / f"{count}.db"
                        src = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
                        try:
                            dst = sqlite3.connect(snap)
                            with dst:
                                src.backup(dst)
                            dst.close()
                        finally:
                            src.close()
                        zf.write(snap, arcname=str(rel))
                        snap.unlink()
                    else:
                        zf.write(path, arcname=str(rel))
                    count += 1
                except (OSError, sqlite3.Error) as exc:
                    errors.append(f"{rel}: {exc}")
    return count, errors


def safe_extract(zip_path: Path, home: Path) -> int:
    home_resolved = home.resolve()
    n = 0
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            target = (home / info.filename).resolve()
            if target != home_resolved and home_resolved not in target.parents:
                raise ValueError(f"refusing to extract outside {home}: {info.filename}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            # Keep secrets (.env, auth.json, ...) owner-only, like Hermes does.
            os.chmod(target, 0o600 if info.filename.endswith((".env", ".json")) else 0o644)
            n += 1
    return n


def cmd_restore(cfg: dict) -> int:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    key = f"{cfg['prefix']}/latest.zip"
    with tempfile.TemporaryDirectory() as tmp:
        zip_path = Path(tmp) / "latest.zip"
        code = _curl(cfg, "GET", key, download=zip_path)
        if code == 404:
            log(f"no backup at s3://{cfg['bucket']}/{key} yet; starting fresh")
            return 0
        if code != 200:
            BLOCK_MARKER.write_text(f"restore failed with HTTP {code}\n")
            log(
                f"restore FAILED (HTTP {code}); backups are blocked for this boot "
                "so the empty disk can't overwrite the remote copy"
            )
            return 1
        try:
            n = safe_extract(zip_path, HOME)
        except (zipfile.BadZipFile, ValueError, OSError) as exc:
            BLOCK_MARKER.write_text(f"extract failed: {exc}\n")
            log(f"restore FAILED while extracting ({exc}); backups are blocked for this boot")
            return 1
    log(f"restored {n} files from s3://{cfg['bucket']}/{key}")
    return 0


def cmd_backup(cfg: dict) -> int:
    if BLOCK_MARKER.exists():
        log(f"skipping backup: {BLOCK_MARKER.read_text().strip()} (redeploy to retry the restore)")
        return 1
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    max_bytes = int(os.environ.get("STATE_MAX_MB", "200")) * 1024 * 1024
    with tempfile.TemporaryDirectory(dir=RUN_DIR) as tmp:
        zip_path = Path(tmp) / "latest.zip"
        count, errors = build_archive(HOME, zip_path)
        for err in errors[:10]:
            log(f"  could not archive {err}")
        size = zip_path.stat().st_size
        if size > max_bytes:
            log(f"archive is {size // 1024 // 1024} MB, over STATE_MAX_MB; not uploading")
            return 1
        key = f"{cfg['prefix']}/latest.zip"
        code = _curl(cfg, "PUT", key, upload=zip_path)
        if code != 200:
            log(f"upload FAILED (HTTP {code})")
            return 1
        log(f"backed up {count} files ({size // 1024} KB) to s3://{cfg['bucket']}/{key}")
        # One extra copy per UTC day, so a bad `latest` can be rolled back.
        today = _dt.datetime.now(_dt.UTC).strftime("%Y-%m-%d")
        last = LAST_DAILY_MARKER.read_text().strip() if LAST_DAILY_MARKER.exists() else ""
        daily_key = f"{cfg['prefix']}/daily/{today}.zip"
        if last != today and _curl(cfg, "PUT", daily_key, upload=zip_path) == 200:
            LAST_DAILY_MARKER.write_text(today + "\n")
    return 1 if errors else 0


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in ("backup", "restore"):
        print("usage: state-sync.py backup|restore", file=sys.stderr)
        return 2
    cfg = s3_config()
    if cfg is None:
        return 0
    return cmd_restore(cfg) if sys.argv[1] == "restore" else cmd_backup(cfg)


if __name__ == "__main__":
    raise SystemExit(main())
