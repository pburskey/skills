#!/usr/bin/env python3
"""Verify organized media and optionally quarantine exact destination duplicates."""
import argparse
import hashlib
import os
import re
import stat
import sys
import uuid
from datetime import datetime
from pathlib import Path


EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".heic", ".heif", ".cr3", ".mp4", ".mov", ".mkv", ".avi", ".m4v", ".3gp", ".gif"}
CHUNK_SIZE = 1024 * 1024


def is_date_folder(name):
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


def album_scope(file_path, root):
    """Return organizer-compatible album directory components relative to root."""
    return tuple(part for part in file_path.relative_to(root).parts[:-1]
                 if not part.isdecimal() and not is_date_folder(part))


def checked_directory(value):
    path = Path(os.path.abspath(value))
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode):
            raise ValueError(f"symlink in directory path: {current}")
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"not a directory: {current}")
    return path


def within(path, root):
    return path == root or root in path.parents


def walk_media(root, excluded=None):
    files = []
    errors = []

    def onerror(error):
        errors.append(str(error))

    for directory, dirs, names in os.walk(root, topdown=True, onerror=onerror, followlinks=False):
        base = Path(directory)
        for name in sorted(dirs):
            path = base / name
            if path == excluded:
                dirs.remove(name)
            elif path.is_symlink():
                dirs.remove(name)
                errors.append(f"skipped symlink directory: {path}")
        dirs.sort()
        for name in sorted(names):
            path = base / name
            if path.suffix.lower() not in EXTENSIONS:
                continue
            try:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError("not a regular file (or is a symlink)")
                files.append(path)
            except (OSError, ValueError) as error:
                errors.append(f"{path}: {error}")
    return files, errors


def open_regular(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"not a regular file: {path}")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def signature(path):
    digest = hashlib.sha256()
    with open_regular(path) as stream:
        before = os.fstat(stream.fileno())
        for block in iter(lambda: stream.read(CHUNK_SIZE), b""):
            digest.update(block)
        after = os.fstat(stream.fileno())
        if identity(before) != identity(after):
            raise ValueError(f"file changed while reading: {path}")
    return before.st_size, digest.digest()


def identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def same_bytes(first, second):
    with open_regular(first) as left, open_regular(second) as right:
        before = (identity(os.fstat(left.fileno())), identity(os.fstat(right.fileno())))
        equal = True
        while True:
            a, b = left.read(CHUNK_SIZE), right.read(CHUNK_SIZE)
            if a != b:
                equal = False
                break
            if not a:
                break
        after = (identity(os.fstat(left.fileno())), identity(os.fstat(right.fileno())))
        if before != after:
            raise ValueError(f"file changed during comparison: {first} or {second}")
        return equal


def quarantine_file(duplicate, keeper, quarantine):
    # Hard-linking first keeps an intact copy even if removing the original fails.
    if not same_bytes(duplicate, keeper):
        raise ValueError(f"duplicate no longer matches keeper: {duplicate}")
    original = duplicate.lstat()
    if original.st_nlink != 1:
        raise ValueError(f"refusing to quarantine a multiply linked file: {duplicate}")
    target = quarantine / f"{uuid.uuid4().hex}_{duplicate.name}"
    os.link(duplicate, target, follow_symlinks=False)
    linked = target.lstat()
    current = duplicate.lstat()
    if not stat.S_ISREG(linked.st_mode) or (linked.st_dev, linked.st_ino) != (original.st_dev, original.st_ino) or identity(linked) != identity(current):
        raise ValueError(f"file changed during quarantine; retained {duplicate} and {target}")
    os.unlink(duplicate)
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, help="original media directory")
    parser.add_argument("--dest", required=True, help="organized media directory")
    parser.add_argument("--quarantine", help="existing separate directory for duplicate destination files (modifies destination)")
    args = parser.parse_args(argv)
    try:
        source = checked_directory(args.source)
        dest = checked_directory(args.dest)
        quarantine = checked_directory(args.quarantine) if args.quarantine else None
        if within(source, dest):
            raise ValueError("source must not be equal to or inside destination")
        if quarantine and (within(quarantine, source) or within(source, quarantine) or within(quarantine, dest) or within(dest, quarantine)):
            raise ValueError("quarantine must be separate from source and destination")
    except (OSError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2

    sources, source_errors = walk_media(source, dest if within(dest, source) else None)
    destinations, dest_errors = walk_media(dest)
    errors = source_errors + dest_errors
    index = {}
    duplicates = []
    for path in destinations:
        try:
            key = (album_scope(path, dest), signature(path))
            groups = index.setdefault(key, [])
            keeper = next((candidate for candidate in groups if same_bytes(path, candidate)), None)
            if keeper is None:
                groups.append(path)
            else:
                duplicates.append((path, keeper))
                print(f"DUPLICATE {str(path)!r} keeper={str(keeper)!r}")
        except (OSError, ValueError) as error:
            errors.append(f"{path}: {error}")

    missing = 0
    for path in sources:
        try:
            key = (album_scope(path, source), signature(path))
            match = next((candidate for candidate in index.get(key, []) if same_bytes(path, candidate)), None)
            if match is None:
                missing += 1
                print(f"MISSING {str(path)!r}")
            else:
                print(f"ACCOUNTED {str(path)!r} destination={str(match)!r}")
        except (OSError, ValueError) as error:
            errors.append(f"{path}: {error}")
            print(f"UNREADABLE {str(path)!r}")

    if quarantine and not errors and not missing:
        for duplicate, keeper in duplicates:
            try:
                target = quarantine_file(duplicate, keeper, quarantine)
                print(f"QUARANTINED {str(duplicate)!r} -> {str(target)!r}")
            except (OSError, ValueError) as error:
                errors.append(f"quarantining {duplicate}: {error}")
                break
    elif quarantine and (errors or missing):
        print("Quarantine skipped because verification was incomplete.", file=sys.stderr)

    for error in errors:
        print(f"ERROR: {error}", file=sys.stderr)
    print(f"SUMMARY sources={len(sources)} destinations={len(destinations)} missing={missing} duplicates={len(duplicates)} errors={len(errors)}")
    return 1 if missing or errors else 0


if __name__ == "__main__":
    sys.exit(main())