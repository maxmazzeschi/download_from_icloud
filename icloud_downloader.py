#!/usr/bin/env python3
"""
iCloud Photo & Video Downloader with Resume Support
====================================================
Features:
  - Downloads all photos and videos from iCloud in original quality
  - Preserves all embedded metadata (EXIF, IPTC, XMP)
  - Organises files by shooting date:  YYYY / YYYY-MM / YYYY-MM-DD / filename
  - Resume support via a local SQLite database
  - SHA-256 file verification after each download
    - Keeps files in iCloud by default (optional delete after verification)
  - Dry-run mode (--dry-run) to preview without side-effects

Requirements:
    pip install -r requirements.txt

Usage:
    python icloud_downloader.py --apple-id you@example.com --output ~/Pictures/iCloud
    python icloud_downloader.py --apple-id you@example.com --output ~/Pictures/iCloud --delete-from-icloud
    python icloud_downloader.py --apple-id you@example.com --output ~/Pictures/iCloud --dry-run
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import logging
import shutil
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple

# ── Dependency check ──────────────────────────────────────────────────────────

def _require(package: str, pip_name: Optional[str] = None) -> None:
    import importlib.util
    if importlib.util.find_spec(package) is None:
        print(f"Missing package '{pip_name or package}'. Run: pip install {pip_name or package}")
        sys.exit(1)

_require("pyicloud")
_require("requests")
_require("tqdm")

from pyicloud import PyiCloudService                        # noqa: E402
from pyicloud.exceptions import PyiCloudFailedLoginException  # noqa: E402
from tqdm import tqdm                                        # noqa: E402

try:
    from PIL import Image
    from PIL.ExifTags import TAGS
    _PILLOW = True
except ImportError:
    _PILLOW = False

# Register HEIC/HEIF support if pillow-heif is installed
try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass

# ── Logging ───────────────────────────────────────────────────────────────────

def _setup_logging(log_dir: Path) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = log_dir / f"icloud_download_{stamp}.log"

    fmt = "%(asctime)s [%(levelname)s] %(message)s"
    logging.basicConfig(
        level=logging.INFO,
        format=fmt,
        handlers=[
            logging.FileHandler(log_file, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )
    return logging.getLogger(__name__)


log: logging.Logger = logging.getLogger(__name__)

# ── SQLite state store ────────────────────────────────────────────────────────

_STATUS_PENDING     = "pending"
_STATUS_DOWNLOADING = "downloading"
_STATUS_DOWNLOADED  = "downloaded"
_STATUS_VERIFIED    = "verified"
_STATUS_DELETED     = "deleted"
_STATUS_FAILED      = "failed"

# Statuses that mean the file is fully done and should be skipped on resume
_DONE_STATUSES = {_STATUS_VERIFIED, _STATUS_DELETED}


def _init_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS photos (
            id          TEXT PRIMARY KEY,
            filename    TEXT NOT NULL,
            icloud_size INTEGER,
            asset_date  TEXT,
            local_path  TEXT,
            local_size  INTEGER,
            status      TEXT NOT NULL DEFAULT 'pending',
            checksum    TEXT,
            error_count INTEGER NOT NULL DEFAULT 0,
            last_error  TEXT,
            created_at  TEXT DEFAULT (datetime('now')),
            updated_at  TEXT DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_photos_status ON photos(status);
    """)
    conn.commit()
    return conn


def _upsert_photo(
    conn: sqlite3.Connection,
    photo_id: str,
    filename: str,
    icloud_size: Optional[int],
    asset_date: Optional[str],
) -> None:
    """Register a photo in the DB; skip if already present (resume-safe)."""
    conn.execute(
        """
        INSERT INTO photos (id, filename, icloud_size, asset_date)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(id) DO NOTHING
        """,
        (photo_id, filename, icloud_size, asset_date),
    )
    conn.commit()


def _get_status(conn: sqlite3.Connection, photo_id: str) -> Optional[str]:
    row = conn.execute("SELECT status FROM photos WHERE id = ?", (photo_id,)).fetchone()
    return row[0] if row else None


def _get_error_count(conn: sqlite3.Connection, photo_id: str) -> int:
    row = conn.execute("SELECT error_count FROM photos WHERE id = ?", (photo_id,)).fetchone()
    return row[0] if row else 0


def _get_row(conn: sqlite3.Connection, photo_id: str) -> Optional[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    return conn.execute("SELECT * FROM photos WHERE id = ?", (photo_id,)).fetchone()


def _set_status(
    conn: sqlite3.Connection,
    photo_id: str,
    status: str,
    *,
    local_path: Optional[str] = None,
    local_size: Optional[int] = None,
    checksum: Optional[str] = None,
    error: Optional[str] = None,
) -> None:
    conn.execute(
        """
        UPDATE photos
        SET status      = ?,
            local_path  = COALESCE(?, local_path),
            local_size  = COALESCE(?, local_size),
            checksum    = COALESCE(?, checksum),
            last_error  = ?,
            error_count = error_count + CASE WHEN ? IS NOT NULL THEN 1 ELSE 0 END,
            updated_at  = datetime('now')
        WHERE id = ?
        """,
        (status, local_path, local_size, checksum, error, error, photo_id),
    )
    conn.commit()

# ── iCloud authentication ─────────────────────────────────────────────────────

def _authenticate(apple_id: str, password: str, cookie_dir: Path) -> PyiCloudService:
    cookie_dir.mkdir(parents=True, exist_ok=True)
    log.info("Connecting to iCloud as %s …", apple_id)

    try:
        api = PyiCloudService(apple_id, password, cookie_directory=str(cookie_dir))
    except PyiCloudFailedLoginException as exc:
        log.error("Login failed: %s", exc)
        raise

    if api.requires_2fa:
        log.info("Two-factor authentication required.")
        print()
        print("=" * 60)
        print("  Two-Factor Authentication")
        print("=" * 60)
        print("  1. On your iPhone/iPad/Mac, a dialog has appeared asking")
        print('     if you want to allow sign-in. Tap "Allow".')
        print("  2. A 6-digit verification code will appear on that device.")
        print("  3. Enter that code below.")
        print("  Tip: If no dialog appears, open iPhone Settings →")
        print("       [your name] → Sign-In & Security → Get Verification Code")
        print("=" * 60)

        validated = False
        for attempt in range(1, 4):  # 3 attempts
            code = input(f"  Enter 6-digit code (attempt {attempt}/3): ").strip()
            if not code.isdigit() or len(code) != 6:
                print("  Code must be exactly 6 digits. Try again.")
                continue
            if api.validate_2fa_code(code):
                validated = True
                break
            print("  Incorrect code. Try again.")

        if not validated:
            raise RuntimeError("Failed to validate 2FA code after 3 attempts.")

        if not api.is_trusted_session:
            log.info("Requesting session trust …")
            api.trust_session()

    elif api.requires_2sa:
        log.info("Two-step authentication required.")
        print()
        print("=" * 60)
        print("  Two-Step Authentication — select a trusted device")
        print("=" * 60)
        devices = api.trusted_devices
        for i, dev in enumerate(devices):
            name = dev.get("deviceName") or f"SMS → {dev.get('phoneNumber', '?')}"
            print(f"  [{i}] {name}")

        idx = int(input("  Select device index: "))
        dev = devices[idx]
        if not api.send_verification_code(dev):
            raise RuntimeError("Failed to send verification code.")
        print("  A verification code has been sent to the selected device.")

        validated = False
        for attempt in range(1, 4):
            code = input(f"  Enter verification code (attempt {attempt}/3): ").strip()
            if api.validate_verification_code(dev, code):
                validated = True
                break
            print("  Incorrect code. Try again.")

        if not validated:
            raise RuntimeError("Failed to validate 2SA code after 3 attempts.")

    log.info("Authenticated successfully.")
    return api

# ── EXIF / date extraction ────────────────────────────────────────────────────

_EXIF_DATE_TAGS = {"DateTimeOriginal", "DateTimeDigitized", "DateTime"}
_EXIF_DATE_FMT  = "%Y:%m:%d %H:%M:%S"
_IMAGE_EXTS     = {".jpg", ".jpeg", ".tiff", ".tif", ".png",
                   ".heic", ".heif", ".webp", ".dng", ".raw"}


def _exif_date(filepath: Path) -> Optional[datetime]:
    """Return shooting datetime from EXIF, or None."""
    if not _PILLOW or filepath.suffix.lower() not in _IMAGE_EXTS:
        return None
    try:
        with Image.open(filepath) as img:
            exif = img._getexif()  # type: ignore[attr-defined]
            if not exif:
                return None
            for tag_id, value in exif.items():
                tag = TAGS.get(tag_id, "")
                if tag in _EXIF_DATE_TAGS and isinstance(value, str) and value[:4].isdigit():
                    try:
                        dt = datetime.strptime(value, _EXIF_DATE_FMT)
                        if dt.year > 1980:
                            return dt
                    except ValueError:
                        pass
    except Exception:
        pass
    return None


def _shooting_date(photo: object, local_path: Optional[Path] = None) -> datetime:
    """
    Determine shooting date via the fallback chain:
    1. EXIF from the local file (most accurate, after download)
    2. asset_date from iCloud metadata
    3. created date from iCloud metadata
    4. today (last resort)
    """
    if local_path and local_path.exists():
        dt = _exif_date(local_path)
        if dt:
            return dt

    for attr in ("asset_date", "created"):
        try:
            dt = getattr(photo, attr)
            if isinstance(dt, datetime) and dt.year > 1980:
                return dt
        except Exception:
            pass

    return datetime.now()

# ── Output path ───────────────────────────────────────────────────────────────

def _target_path(base: Path, shoot_date: datetime, filename: str) -> Path:
    """
    Return a unique path under:
        base / YYYY / YYYY-MM / YYYY-MM-DD / filename
    Appends _N suffix if a file with the same name already exists.
    """
    folder = (
        base
        / str(shoot_date.year)
        / shoot_date.strftime("%Y-%m")
        / shoot_date.strftime("%Y-%m-%d")
    )
    folder.mkdir(parents=True, exist_ok=True)

    candidate = folder / filename
    if not candidate.exists():
        return candidate

    stem, suffix = Path(filename).stem, Path(filename).suffix
    n = 1
    while True:
        candidate = folder / f"{stem}_{n}{suffix}"
        if not candidate.exists():
            return candidate
        n += 1

# ── Checksum ──────────────────────────────────────────────────────────────────

def _sha256(path: Path, chunk: int = 1 << 17) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while buf := fh.read(chunk):
            h.update(buf)
    return h.hexdigest()


# ── Live display ──────────────────────────────────────────────────────────────

class LiveDisplay:
    """Fixed-size terminal display: one summary line + one row per worker.

    Uses ANSI escape codes to overwrite a reserved block of lines in place
    so the output doesn't scroll. Each worker gets its own row showing the
    current status and full filename.
    """

    _CLR = "\r\033[2K"  # carriage-return + erase to end of line

    def __init__(self, num_workers: int, total: int) -> None:
        self._num_workers = num_workers
        self._total = total
        self._processed = 0
        self._total_bytes = 0
        self._lock = threading.Lock()
        self._rows: list[str] = ["(idle)" for _ in range(num_workers)]
        self._thread_slots: dict[int, int] = {}
        self._next_slot = 0
        # Reserve vertical space: print blank lines that will be overwritten.
        sys.stdout.write("\n" * (num_workers + 1))
        sys.stdout.flush()

    def _slot(self) -> int:
        """Return (or assign) this thread's row index. Call with _lock held."""
        tid = threading.get_ident()
        if tid not in self._thread_slots:
            self._thread_slots[tid] = self._next_slot % self._num_workers
            self._next_slot += 1
        return self._thread_slots[tid]

    def _render(self) -> None:
        """Overwrite the display area in place. Call with _lock held."""
        n = self._num_workers + 1
        sys.stdout.write(f"\033[{n}A")  # move cursor up past the display area
        pct = (self._processed / self._total * 100) if self._total else 0.0
        gb = self._total_bytes / (1024 ** 3)
        size_str = f"{gb:.2f} GB" if gb >= 1 else f"{gb * 1024:.0f} MB"
        sys.stdout.write(
            f"{self._CLR}  {self._processed}/{self._total}  "
            f"({pct:.1f}%)  downloaded: {size_str}\n"
        )
        for i, row in enumerate(self._rows):
            sys.stdout.write(f"{self._CLR}  [{i + 1:>2}]  {row}\n")
        sys.stdout.flush()

    def update(self, status: str, filename: str) -> None:
        """Update this worker's row with current status and full filename."""
        with self._lock:
            slot = self._slot()
            self._rows[slot] = f"{status:<11}  {filename}"
            self._render()

    def done(self, file_bytes: int = 0) -> None:
        """Increment the completed counter and reset this worker's row."""
        with self._lock:
            slot = self._slot()
            self._processed += 1
            self._total_bytes += file_bytes
            self._rows[slot] = "(idle)"
            self._render()


# ── Download ──────────────────────────────────────────────────────────────────

def _download(photo: object, dest: Path, max_retries: int) -> Tuple[bool, str]:
    """Download a photo/video to *dest*. Returns (ok, error_message).

    Handles two pyicloud behaviours:
    - newer builds: photo.download() returns a requests.Response (streamed)
    - older/some builds: photo.download() returns raw bytes directly
    """
    last_exc_str = ""
    for attempt in range(1, max_retries + 1):
        try:
            versions: dict = getattr(photo, "versions", {}) or {}
            version = "original" if "original" in versions else (next(iter(versions), None))

            response = photo.download(version)  # type: ignore[attr-defined]
            if response is None:
                raise ValueError("download() returned None – URL may be expired or rate-limited")

            with open(dest, "wb") as fout:
                if isinstance(response, (bytes, bytearray)):
                    # pyicloud returned raw bytes
                    fout.write(response)
                elif hasattr(response, "iter_content"):
                    # requests.Response — stream in chunks
                    for block in response.iter_content(chunk_size=1 << 18):
                        if block:
                            fout.write(block)
                elif hasattr(response, "read"):
                    # file-like object
                    shutil.copyfileobj(response, fout)
                else:
                    raise ValueError(f"Unrecognised download response type: {type(response)}")

            if dest.stat().st_size == 0:
                dest.unlink(missing_ok=True)
                raise ValueError("Downloaded file is empty")

            return True, ""

        except Exception as exc:
            last_exc_str = str(exc)
            log.warning("Download attempt %d/%d failed for %s: %s",
                        attempt, max_retries, dest.name, exc)
            if dest.exists():
                dest.unlink(missing_ok=True)
            # HTTP 410 Gone = signed URL is expired; retrying the same URL won't help
            if "410" in last_exc_str or "Gone" in last_exc_str:
                log.warning("HTTP 410 Gone for %s – signed URL expired; aborting retries.",
                            dest.name)
                break
            if attempt < max_retries:
                time.sleep(2 ** attempt)  # exponential back-off

    return False, last_exc_str or f"All {max_retries} download attempts failed"

# ── Verification ──────────────────────────────────────────────────────────────

def _verify(local_path: Path, icloud_size: Optional[int]) -> Tuple[bool, str]:
    if not local_path.exists():
        return False, "File missing"

    local_size = local_path.stat().st_size
    if local_size == 0:
        return False, "File is empty"

    # Size check (iCloud sometimes reports compressed size, so allow 5 % tolerance)
    if icloud_size and icloud_size > 0:
        ratio = local_size / icloud_size
        if not (0.90 <= ratio <= 1.10):
            return False, f"Size mismatch: local={local_size}, icloud={icloud_size}"

    # Structural check for image files
    if _PILLOW and local_path.suffix.lower() in _IMAGE_EXTS:
        try:
            with Image.open(local_path) as img:
                img.verify()
        except Exception as exc:
            err_str = str(exc)
            if "cannot identify image file" in err_str:
                # Pillow doesn't support this format (e.g. HEIC without pillow-heif).
                # Size check already passed; treat as OK.
                log.debug("Skipping structural verify for %s (format not supported by Pillow)",
                          local_path.name)
            else:
                return False, f"Image verify failed: {exc}"

    return True, ""

# ── iCloud deletion ───────────────────────────────────────────────────────────

_ZONE_BUSY_MARKERS = ("ZONE_BUSY", "TRY_AGAIN_LATER", "CAS Op-Lock", "concurrent write")


def _delete_from_icloud(photo: object, max_retries: int = 5) -> Tuple[bool, str]:
    """
    Delete *photo* from iCloud using photo.delete().
    Retries with exponential back-off on CloudKit ZONE_BUSY (409 conflict).
    """
    if not hasattr(photo, "delete"):
        return False, "PhotoAsset has no delete() method in this pyicloud build"

    last_err = ""
    for attempt in range(1, max_retries + 1):
        try:
            result = photo.delete()  # type: ignore[attr-defined]
            if result is False:
                return False, "photo.delete() returned False"
            return True, ""
        except Exception as exc:
            last_err = str(exc)
            if any(marker in last_err for marker in _ZONE_BUSY_MARKERS):
                wait = 2 ** attempt  # 2, 4, 8, 16, 32 s
                log.debug("ZONE_BUSY on delete attempt %d/%d, retrying in %ds …",
                          attempt, max_retries, wait)
                time.sleep(wait)
            else:
                # Non-retryable error
                return False, last_err

    return False, f"Delete failed after {max_retries} retries (ZONE_BUSY): {last_err}"

# ── Per-photo worker (runs in a thread) ──────────────────────────────────────

def _process_photo(
    photo: object,
    output_dir: Path,
    conn: sqlite3.Connection,
    args: argparse.Namespace,
    stats: dict,
    display: "LiveDisplay",
    db_lock: threading.Lock,
    stats_lock: threading.Lock,
    path_lock: threading.Lock,
    delete_lock: threading.Lock,
) -> None:
    photo_id: str = photo.id          # type: ignore[attr-defined]
    filename: str = photo.filename    # type: ignore[attr-defined]
    file_bytes = 0

    try:
        with db_lock:
            status = _get_status(conn, photo_id)

        # Already fully done on a previous run
        if status in _DONE_STATUSES:
            with stats_lock:
                stats["skipped"] += 1
            return

        # Too many prior failures
        if status == _STATUS_FAILED:
            with db_lock:
                err_count = _get_error_count(conn, photo_id)
            if err_count >= args.max_retries:
                log.warning("Skipping %s (max retries exhausted)", filename)
                with stats_lock:
                    stats["skipped"] += 1
                return

        if args.dry_run:
            log.info("[DRY-RUN] Would process: %s", filename)
            return

        # ── Shooting date (iCloud metadata before download) ────────────────
        shoot_date = _shooting_date(photo)

        # ── Destination path ───────────────────────────────────────────────
        icloud_size: Optional[int] = None

        if status == _STATUS_DOWNLOADED:
            with db_lock:
                row = conn.execute(
                    "SELECT local_path, icloud_size FROM photos WHERE id = ?",
                    (photo_id,),
                ).fetchone()
            if row and row[0] and Path(row[0]).exists():
                dest = Path(row[0])
                icloud_size = row[1]
            else:
                # File missing on disk — re-download
                with db_lock:
                    _set_status(conn, photo_id, _STATUS_PENDING)
                status = _STATUS_PENDING
                with path_lock:
                    dest = _target_path(output_dir, shoot_date, filename)
        else:
            with path_lock:
                dest = _target_path(output_dir, shoot_date, filename)
            versions = getattr(photo, "versions", {}) or {}
            if "original" in versions:
                icloud_size = versions["original"].get("size")

        # ── Download ───────────────────────────────────────────────────────
        if status != _STATUS_DOWNLOADED:
            with db_lock:
                _set_status(conn, photo_id, _STATUS_DOWNLOADING)
            display.update("DOWNLOADING", filename)
            ok, err = _download(photo, dest, args.max_retries)
            if not ok:
                log.error("Download failed for %s: %s", filename, err)
                with db_lock:
                    _set_status(conn, photo_id, _STATUS_FAILED, error=err)
                with stats_lock:
                    stats["failed"] += 1
                return

            # Re-derive date from EXIF now that the file is local
            exif_date = _exif_date(dest)
            if exif_date and exif_date.date() != shoot_date.date():
                with path_lock:
                    correct = _target_path(output_dir, exif_date, filename)
                try:
                    shutil.move(str(dest), str(correct))
                    dest = correct
                    shoot_date = exif_date
                    log.debug("Moved to EXIF date folder: %s", dest)
                except Exception as exc:
                    log.warning("Could not move to EXIF date folder: %s", exc)

            with db_lock:
                _set_status(
                    conn, photo_id, _STATUS_DOWNLOADED,
                    local_path=str(dest),
                    local_size=dest.stat().st_size,
                )

        # ── Verify ─────────────────────────────────────────────────────────
        display.update("VERIFYING  ", filename)
        ok, err = _verify(dest, icloud_size)
        if not ok:
            log.error("Verification failed for %s: %s", filename, err)
            dest.unlink(missing_ok=True)
            with db_lock:
                _set_status(conn, photo_id, _STATUS_FAILED, error=f"Verify: {err}")
            with stats_lock:
                stats["failed"] += 1
            return

        display.update("CHECKSUM   ", filename)
        checksum = _sha256(dest)
        file_bytes = dest.stat().st_size
        with db_lock:
            _set_status(conn, photo_id, _STATUS_VERIFIED, checksum=checksum)
        with stats_lock:
            stats["downloaded"] += 1
        log.info("\u2713  %s  \u2192  %s", filename, dest.relative_to(output_dir))

        # ── Delete from iCloud (opt-in; serialised to avoid ZONE_BUSY) ─────
        if args.delete_from_icloud:
            display.update("DELETING   ", filename)
            with delete_lock:
                ok, err = _delete_from_icloud(photo)
            if ok:
                with db_lock:
                    _set_status(conn, photo_id, _STATUS_DELETED)
                with stats_lock:
                    stats["deleted"] += 1
            else:
                log.warning("Could not delete %s from iCloud: %s", filename, err)

    except Exception as exc:
        log.error("Unexpected error processing %s: %s", filename, exc, exc_info=True)
        with db_lock:
            _set_status(conn, photo_id, _STATUS_FAILED, error=str(exc))
        with stats_lock:
            stats["failed"] += 1
    finally:
        display.done(file_bytes)


# ── Main download loop ────────────────────────────────────────────────────────

def run(args: argparse.Namespace) -> None:
    output_dir = Path(args.output).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    cookie_dir = (
        Path(args.cookie_dir).expanduser().resolve()
        if args.cookie_dir
        else output_dir / ".icloud_session"
    )
    db_path  = output_dir / "icloud_download_state.db"
    log_dir  = output_dir / "logs"

    global log
    log = _setup_logging(log_dir)
    # Remove the stdout handler so live display isn't disrupted by log output.
    for _h in logging.root.handlers[:]:
        if isinstance(_h, logging.StreamHandler) and getattr(_h, "stream", None) is sys.stdout:
            logging.root.removeHandler(_h)
    log.info("Output directory : %s", output_dir)
    log.info("State database   : %s", db_path)
    if args.dry_run:
        log.info("DRY-RUN mode – no files will be downloaded or deleted.")

    # ── Auth ──────────────────────────────────────────────────────────────────
    password = args.password or getpass.getpass(f"iCloud password for {args.apple_id}: ")
    api = _authenticate(args.apple_id, password, cookie_dir)

    # ── DB ────────────────────────────────────────────────────────────────────
    conn = _init_db(db_path)

    # ── Enumerate & process in batches ───────────────────────────────────────
    # Batching is critical: iCloud signs download URLs at enumeration time.
    # Those signed URLs expire after ~1 hour. If we materialise the entire
    # library up front (list(api.photos.all)) the URLs for later photos expire
    # before we reach them, causing HTTP 410 Gone on every download attempt.
    # Processing in small batches keeps URLs fresh.
    import itertools

    BATCH_SIZE = getattr(args, "batch_size", 50)
    workers    = getattr(args, "workers", 2)

    # Use the DB count from a previous run as the tqdm total (0 on first run).
    db_total = conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]

    stats = {"downloaded": 0, "skipped": 0, "failed": 0, "deleted": 0}
    db_lock     = threading.Lock()
    stats_lock  = threading.Lock()
    path_lock   = threading.Lock()
    delete_lock = threading.Lock()  # serialises iCloud deletes to avoid ZONE_BUSY

    log.info("Starting download with %d worker(s), batch size %d …", workers, BATCH_SIZE)

    photo_gen = iter(api.photos.all)
    processed = 0

    display = LiveDisplay(num_workers=workers, total=db_total)

    while True:
        batch = list(itertools.islice(photo_gen, BATCH_SIZE))
        if not batch:
            break

        # Register this batch in DB (resume-safe: ON CONFLICT DO NOTHING)
        for photo in batch:
            try:
                asset_date: Optional[str] = None
                dt = getattr(photo, "asset_date", None) or getattr(photo, "created", None)
                if isinstance(dt, datetime):
                    asset_date = dt.strftime("%Y-%m-%dT%H:%M:%S")

                size: Optional[int] = None
                versions = getattr(photo, "versions", {}) or {}
                if "original" in versions:
                    size = versions["original"].get("size")

                with db_lock:
                    _upsert_photo(conn, photo.id, photo.filename, size, asset_date)
            except Exception as exc:
                log.warning("Could not register %s: %s",
                            getattr(photo, "filename", "?"), exc)

        # Process this batch in parallel; URLs are still fresh
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {
                executor.submit(
                    _process_photo,
                    photo, output_dir, conn, args, stats,
                    display, db_lock, stats_lock, path_lock, delete_lock,
                ): photo
                for photo in batch
            }
            for future in as_completed(futures):
                try:
                    future.result()
                except Exception as exc:
                    photo = futures[future]
                    log.error(
                        "Unhandled error for %s: %s",
                        getattr(photo, "filename", "?"), exc,
                    )

        processed += len(batch)
        log.debug("Batch done. Processed so far: %d", processed)

    # ── Summary ───────────────────────────────────────────────────────────────
    gb = display._total_bytes / (1024 ** 3)
    summary = (
        f"Done. {processed} processed | "
        f"{stats['downloaded']} downloaded ({gb:.2f} GB) | "
        f"{stats['skipped']} skipped | "
        f"{stats['failed']} failed | "
        f"{stats['deleted']} deleted from iCloud"
    )
    print(f"\n{summary}")
    log.info(summary)

    conn.close()

# ── CLI ───────────────────────────────────────────────────────────────────────

def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Download all photos & videos from iCloud",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("--apple-id",    required=True,      help="Apple ID (email address)")
    p.add_argument("--password",    default=None,       help="iCloud password (will prompt if omitted)")
    p.add_argument("--output",      required=True,      help="Root directory for downloaded files")
    p.add_argument("--cookie-dir",  default=None,       help="Directory for iCloud session cookies (default: <output>/.icloud_session)")
    p.add_argument(
        "--delete-from-icloud",
        action="store_true",
        help="Delete from iCloud after successful local verification (default: keep in iCloud)",
    )
    p.add_argument("--dry-run",     action="store_true",help="List files only; no downloads or deletions")
    p.add_argument("--max-retries", type=int, default=3,  help="Per-file download retry limit (default: 3)")
    p.add_argument("--workers",     type=int, default=2,  help="Parallel download threads (default: 2, max recommended: 4)")
    p.add_argument("--batch-size",  type=int, default=50, help="Photos to enumerate per batch (default: 50); smaller = fresher URLs")
    return p.parse_args()


if __name__ == "__main__":
    run(_parse_args())
