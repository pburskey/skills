#!/usr/bin/env python3
"""Photo/video organizer: EXIF dates, MD5 dedup, and standard file names.

Output layout:
    <dest>/<YYYY>/<YYYY_MM>/<YYYY_MM_DD-HH_MM_SS>[_N].<ext>
    <dest>/<YYYY>/<album path>/<YYYY_MM_DD-HH_MM_SS>[_N].<ext>

Example:
    /mnt/network_photos/Organized/2026/2026_10/2026_10_13-19_42_05.jpg
    /mnt/network_photos/Organized/2026/2026_10/2026_10_13-19_42_05_1.jpg  (same-second collision)

Requirements:
    pip install pillow
Optional:
    pip install pillow-heif     (REQUIRED for HEIC/HEIF; those files are skipped without it)
    ffprobe (part of ffmpeg)    (capture dates for videos)
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

try:
    from pillow_heif import register_heif_opener

    register_heif_opener()
    HEIF_AVAILABLE = True
except ImportError:
    HEIF_AVAILABLE = False

# Configuration defaults (all overridable from the command line)
SOURCE_DIR = "/mnt/network_photos/Unsorted"
DEST_DIR = "/mnt/network_photos/Organized"

# Extension routing groups (must remain lowercase for safe matching)
HEIF_EXTENSIONS = {".heic", ".heif"}  # needs pillow-heif to be read
PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".cr3"} | HEIF_EXTENSIONS
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".m4v", ".3gp"}
GIF_EXTENSIONS = {".gif"}
ALL_SUPPORTED = PHOTO_EXTENSIONS | VIDEO_EXTENSIONS | GIF_EXTENSIONS

# NAS / OS housekeeping folders that should never be treated as media
JUNK_DIRS = {"@eaDir", "@Recycle", "#recycle", ".AppleDouble", ".Trash", ".Trashes"}

HASH_CACHE_NAME = ".organizer_hash_cache.json"
YEAR_FORMAT = "%Y"                          # folder: 2026
MONTH_FORMAT = "%Y_%m"                      # folder: 2026_10
FILENAME_FORMAT = "%Y_%m_%d-%H_%M_%S"       # file:   2026_10_13-19_42_05
MIN_VALID_YEAR = 1990  # rejects bogus 1904/1970 epoch dates



# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def is_junk(path, root):
    """True for macOS '._' sidecar files and NAS housekeeping folders."""
    if path.name.startswith("._"):
        return True
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        parts = path.parts
    return any(part in JUNK_DIRS for part in parts)


def calculate_md5(file_path, chunk_size=1024 * 1024):
    """Calculates the MD5 checksum of a file in chunks."""
    hash_md5 = hashlib.md5()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(chunk_size), b""):
            hash_md5.update(chunk)
    return hash_md5.hexdigest()


def load_hash_cache(cache_path):
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_hash_cache(cache_path, cache):
    """Writes the cache atomically so an interrupted run can't corrupt it."""
    tmp = Path(str(cache_path) + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f)
        os.replace(tmp, cache_path)
    except OSError as e:
        print(f"Warning: could not save hash cache: {e}")


def get_existing_hashes(dest_path, cache_path):
    """Hashes the destination library, reusing cached hashes for unchanged files.

    Returns (set_of_album_scope_and_hash_pairs, fresh_cache_dict).
    """
    seen_hashes = set()
    new_cache = {}
    if not dest_path.exists():
        return seen_hashes, new_cache

    old_cache = load_hash_cache(cache_path)
    print("Scanning destination for existing file hashes...")
    reused = hashed = failed = 0

    for file_path in dest_path.rglob("*"):
        if not file_path.is_file() or file_path.suffix.lower() not in ALL_SUPPORTED:
            continue
        if is_junk(file_path, dest_path):
            continue
        try:
            st = file_path.stat()
            key = str(file_path.relative_to(dest_path))
            entry = old_cache.get(key)
            if entry and entry.get("size") == st.st_size and entry.get("mtime_ns") == st.st_mtime_ns:
                md5 = entry["md5"]
                reused += 1
            else:
                md5 = calculate_md5(file_path)
                hashed += 1
            new_cache[key] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "md5": md5}
            seen_hashes.add((album_parts(file_path, dest_path), md5))
        except (OSError, KeyError):
            failed += 1

    print(
        f"Found {len(seen_hashes)} unique scoped files already organized "
        f"({reused} from cache, {hashed} newly hashed, {failed} unreadable)."
    )
    return seen_hashes, new_cache


# --------------------------------------------------------------------------- #
# Dates
# --------------------------------------------------------------------------- #
def parse_exif_datetime(value):
    if not isinstance(value, str):
        return None
    value = value.strip().strip("\x00")[:19]
    try:
        dt = datetime.strptime(value, "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None
    return dt if dt.year >= MIN_VALID_YEAR else None


def get_exif_date(file_path):
    """Reads capture date via the public EXIF API (works for JPEG, PNG, WebP, HEIC)."""
    try:
        with Image.open(file_path) as img:
            exif = img.getexif()
            if not exif:
                return None
            try:
                exif_ifd = exif.get_ifd(0x8769)  # Exif sub-IFD
            except Exception:
                exif_ifd = {}
            candidates = [
                exif_ifd.get(36867),  # DateTimeOriginal
                exif_ifd.get(36868),  # DateTimeDigitized
                exif.get(306),        # DateTime (IFD0)
            ]
    except Exception:
        return None

    for value in candidates:
        dt = parse_exif_datetime(value)
        if dt:
            return dt
    return None


def get_video_date(file_path):
    """Reads the container 'creation_time' tag with ffprobe (UTC -> local time)."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        result = subprocess.run(
            [
                ffprobe, "-v", "quiet", "-print_format", "json",
                "-show_entries", "format_tags=creation_time", "-i", str(file_path),
            ],
            capture_output=True, text=True, timeout=30,
        )
        tags = json.loads(result.stdout or "{}").get("format", {}).get("tags", {})
        raw = {k.lower(): v for k, v in tags.items()}.get("creation_time")
        if not raw:
            return None
        dt_utc = datetime.strptime(raw[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        dt = dt_utc.astimezone().replace(tzinfo=None)
        return dt if dt.year >= MIN_VALID_YEAR else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def get_media_date(file_path, ext):
    """Returns (datetime, source_label). Falls back to file modified time."""
    if ext in PHOTO_EXTENSIONS or ext in GIF_EXTENSIONS:
        dt = get_exif_date(file_path)
        if dt:
            return dt, "EXIF"
    elif ext in VIDEO_EXTENSIONS:
        dt = get_video_date(file_path)
        if dt:
            return dt, "video metadata"
    return datetime.fromtimestamp(os.path.getmtime(file_path)), "file modified time"


# --------------------------------------------------------------------------- #
# Main workflow
# --------------------------------------------------------------------------- #
def is_date_folder(name):
    """Recognize numeric year, year-month and full date folder names."""
    if re.fullmatch(r"\d{4}", name):
        return True
    for pattern, fmt in (
        (r"\d{4}[-_.]\d{1,2}", "%Y-%m"),
        (r"\d{4}[-_.]\d{1,2}[-_.]\d{1,2}", "%Y-%m-%d"),
        (r"\d{8}", "%Y%m%d"),
    ):
        if re.fullmatch(pattern, name):
            try:
                datetime.strptime(name.replace("_", "-").replace(".", "-"), fmt)
                return True
            except ValueError:
                return False
    return False


def album_parts(file_path, source_path):
    return tuple(part for part in file_path.relative_to(source_path).parts[:-1]
                 if not part.isdecimal() and not is_date_folder(part))


def unique_destination(target_dir, base_name, ext, reserved):
    """Insert _1, _2... when the name exists or is reserved during this run."""
    candidate = target_dir / f"{base_name}{ext}"
    counter = 1
    while candidate.exists() or candidate in reserved:
        candidate = target_dir / f"{base_name}_{counter}{ext}"
        counter += 1
    return candidate


def organize_media(args):
    source_path = Path(args.source)
    dest_path = Path(args.dest)

    if not source_path.is_dir():
        print(f"Source directory {args.source} does not exist.")
        return 1

    if args.dry_run:
        print("\n*** DRY RUN MODE ENABLED - No files will be copied ***\n")
    if not HEIF_AVAILABLE:
        print("WARNING: pillow-heif not installed, so .heic/.heif files will be SKIPPED "
              "(fix with: pip install pillow-heif).")
    if not shutil.which("ffprobe"):
        print("Note: ffprobe not found, so videos will be dated by file modified time.")

    cache_path = dest_path / HASH_CACHE_NAME
    seen_hashes, hash_cache = get_existing_hashes(dest_path, cache_path)

    # If the destination lives inside the source, never re-process organized files.
    source_resolved = source_path.resolve()
    dest_resolved = dest_path.resolve()
    skip_dest_inside_source = source_resolved in dest_resolved.parents

    reserved = set()
    stats = {
        "processed": 0, "duplicates": 0, "copied": 0, "errors": 0,
    }
    unsupported = Counter()

    print(f"\nStarting multi-media scan from {args.source}...")

    try:
        for file_path in sorted(source_path.rglob("*")):
            if not file_path.is_file():
                continue
            ext = file_path.suffix.lower()
            if is_junk(file_path, source_path):
                continue
            if skip_dest_inside_source and dest_resolved in file_path.resolve().parents:
                continue
            if ext not in ALL_SUPPORTED:
                unsupported[ext or "(no extension)"] += 1
                continue

            print(f"\nChecking: {file_path.name}")
            stats["processed"] += 1

            if ext in HEIF_EXTENSIONS and not HEIF_AVAILABLE:
                print("-> [SKIPPED] HEIC/HEIF needs pillow-heif (pip install pillow-heif).")
                stats["errors"] += 1
                continue

            # 1. MD5 deduplication
            try:
                file_hash = calculate_md5(file_path)
            except OSError as e:
                print(f"-> Error reading hash: {e}")
                stats["errors"] += 1
                continue

            albums = album_parts(file_path, source_path)
            scoped_hash = (albums, file_hash)
            if scoped_hash in seen_hashes:
                print("-> [DUPLICATE] Matches a file in the same album scope. Skipped.")
                stats["duplicates"] += 1
                continue

            # 2. Capture date -> year/month folders and new file name
            dt, date_source = get_media_date(file_path, ext)
            year_folder = dt.strftime(YEAR_FORMAT)
            month_folder = dt.strftime(MONTH_FORMAT)
            print(f"-> [DATE] {dt:%Y-%m-%d %H:%M:%S} (from {date_source})")

            # 3. Preserve album folders under the capture year, otherwise use the month.
            target_dir = dest_path / year_folder / Path(*albums or (month_folder,))
            dest_file = unique_destination(
                target_dir, dt.strftime(FILENAME_FORMAT), ext, reserved
            )
            reserved.add(dest_file)

            if args.dry_run:
                seen_hashes.add(scoped_hash)
                stats["copied"] += 1
                print(f"-> [DRY RUN] Would copy to: {dest_file}")
                continue

            # 4. Copy to a temp name, then rename, so an interrupted run never
            #    leaves a truncated file that looks like a real one.
            tmp_file = dest_file.with_name(dest_file.name + ".part")
            try:
                target_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(file_path, tmp_file)
                os.replace(tmp_file, dest_file)
            except OSError as e:
                print(f"-> [ERROR] Copy failed: {e}")
                try:
                    tmp_file.unlink()
                except OSError:
                    pass
                reserved.discard(dest_file)
                stats["errors"] += 1
                continue

            seen_hashes.add(scoped_hash)
            st = dest_file.stat()
            hash_cache[str(dest_file.relative_to(dest_path))] = {
                "size": st.st_size, "mtime_ns": st.st_mtime_ns, "md5": file_hash,
            }
            stats["copied"] += 1
            print(f"-> [COPIED] To: {dest_file}")
    finally:
        if not args.dry_run and dest_path.exists():
            save_hash_cache(cache_path, hash_cache)

    print("\n" + "=" * 40)
    print(" SUMMARY ")
    print("=" * 40)
    print(f"Supported files scanned: {stats['processed']}")
    print(f"Duplicates caught   : {stats['duplicates']}")
    print(f"Files {'planned' if args.dry_run else 'copied':<12}: {stats['copied']}")
    print(f"Errors / skipped    : {stats['errors']}")
    print(f"Unsupported files skipped: {sum(unsupported.values())}")
    for extension, count in sorted(unsupported.items()):
        print(f"  {extension}: {count}")
    print("=" * 40)
    return 1 if stats["errors"] else 0


def build_arg_parser():
    parser = argparse.ArgumentParser(
        description=(
            "Multi-media organizer: EXIF/video dates, MD5 dedup, "
            "year/month or year/album folders and yyyy_mm_dd-hh_mm_ss file names."
        )
    )
    parser.add_argument("--source", default=SOURCE_DIR, help=f"Source folder (default: {SOURCE_DIR})")
    parser.add_argument("--dest", default=DEST_DIR, help=f"Destination library (default: {DEST_DIR})")
    parser.add_argument("--dry-run", action="store_true", help="Preview sorting without copying files.")
    return parser


if __name__ == "__main__":
    cli_args = build_arg_parser().parse_args()
    sys.exit(organize_media(cli_args))
