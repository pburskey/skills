#!/usr/bin/env python3
"""Preview or archive source media that exists byte-for-byte in a destination."""
import argparse
import errno
import importlib.util
import os
import shutil
import stat
import sys
from collections import Counter
from pathlib import Path


_spec = importlib.util.spec_from_file_location(
    "media_deduplicate", Path(__file__).resolve().parents[2] / "media-deduplication/scripts/media_deduplicate.py"
)
dedup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dedup)


def archive_parent(root, relative):
    current = root
    for part in relative.parts:
        current = current / part
        try:
            current.mkdir()
        except FileExistsError:
            pass
        info = current.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"archive path is not a real directory: {current}")
    return current


def archive_file(path, match, source, archive):
    original = path.lstat()
    if not stat.S_ISREG(original.st_mode):
        raise ValueError("source is not a regular file")
    parent = archive_parent(archive, path.relative_to(source).parent)
    n = 0
    while True:
        name = path.name if n == 0 else f"{path.stem}_{n}{path.suffix}"
        target = parent / name
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            break
        except FileExistsError:
            n += 1
    verified = False
    try:
        with os.fdopen(fd, "wb") as output, dedup.open_regular(path) as input_file:
            if dedup.identity(os.fstat(input_file.fileno())) != dedup.identity(original):
                raise ValueError("source changed before copying")
            shutil.copyfileobj(input_file, output, dedup.CHUNK_SIZE)
            output.flush()
            os.fsync(output.fileno())
        if not dedup.same_bytes(path, target):
            raise ValueError("archive copy does not match source")
        if not dedup.same_bytes(path, match):
            raise ValueError("destination no longer matches source")
        if dedup.identity(path.lstat()) != dedup.identity(original):
            raise ValueError("source changed during archiving")
        verified = True
        try:
            os.unlink(path)
        except OSError as error:
            raise OSError(f"could not remove source; verified archive retained at {target}: {error}") from error
        return target
    finally:
        if not verified:
            try:
                target.unlink()
            except OSError:
                pass


def unsupported_files(root):
    counts = Counter()
    errors = []
    for directory, dirs, names in os.walk(root, followlinks=False, onerror=lambda e: errors.append(str(e))):
        dirs[:] = [name for name in dirs if not (Path(directory) / name).is_symlink()]
        for name in names:
            path = Path(directory) / name
            if path.suffix.lower() not in dedup.EXTENSIONS:
                counts[path.suffix.lower() or "(no extension)"] += 1
    return counts, errors


def remove_empty_directories(root):
    removed = 0
    errors = []
    for directory, _, _ in os.walk(root, topdown=False, followlinks=False,
                                    onerror=lambda error: errors.append(str(error))):
        path = Path(directory)
        if path == root:
            continue
        try:
            os.rmdir(path)
            removed += 1
            print(f"REMOVED EMPTY DIRECTORY {str(path)!r}")
        except OSError as error:
            if error.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                errors.append(f"removing directory {path}: {error}")
    return removed, errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    parser.add_argument("--dest", required=True)
    parser.add_argument("--archive", required=True)
    parser.add_argument("--execute", action="store_true", help="copy verified matches and delete their sources")
    args = parser.parse_args(argv)
    try:
        source, dest, archive = (dedup.checked_directory(p) for p in (args.source, args.dest, args.archive))
        for left, right in ((source, dest), (source, archive), (dest, archive)):
            if dedup.within(left, right) or dedup.within(right, left):
                raise ValueError("source, destination and archive must be separate non-overlapping directories")
    except (OSError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2

    sources, source_errors = dedup.walk_media(source)
    destinations, dest_errors = dedup.walk_media(dest)
    unsupported, unsupported_errors = unsupported_files(source)
    errors = source_errors + dest_errors + unsupported_errors
    index = {}
    for path in destinations:
        try:
            key = (dedup.album_scope(path, dest), dedup.signature(path))
            index.setdefault(key, []).append(path)
        except (OSError, ValueError) as error:
            errors.append(f"{path}: {error}")

    matches = []
    missing = []
    failed = []
    for path in sources:
        try:
            key = (dedup.album_scope(path, source), dedup.signature(path))
            match = next((candidate for candidate in index.get(key, [])
                          if dedup.same_bytes(path, candidate)), None)
            if match is None:
                missing.append(path)
                print(f"MISSING {str(path)!r}")
            else:
                matches.append((path, match))
                print(f"MATCH {str(path)!r} destination={str(match)!r}")
        except (OSError, ValueError) as error:
            failed.append((path, str(error)))

    archived = 0
    if args.execute and errors:
        print("Archiving blocked: directory scan or destination indexing failed.")
        failed.extend((path, "verification incomplete") for path, _ in matches)
    elif args.execute:
        for path, match in matches:
            try:
                target = archive_file(path, match, source, archive)
                archived += 1
                print(f"ARCHIVED {str(path)!r} -> {str(target)!r}")
            except (OSError, ValueError) as error:
                failed.append((path, str(error)))

    directories_removed = 0
    if args.execute and not errors:
        directories_removed, cleanup_errors = remove_empty_directories(source)
        errors.extend(cleanup_errors)

    for error in errors:
        print(f"ERROR: {error}")
    print(f"SUMMARY sources={len(sources)} destinations={len(destinations)} matched={len(matches)} "
          f"{'archived' if args.execute else 'would_archive'}={archived if args.execute else (0 if errors else len(matches))} "
          f"missing={len(missing)} failed={len(failed)} errors={len(errors)} "
          f"unsupported={sum(unsupported.values())} directories_removed={directories_removed}")
    for extension, count in sorted(unsupported.items()):
        print(f"  unsupported {extension}: {count}")
    if missing or failed or errors:
        print("NOT ARCHIVED:")
        for path in missing:
            print(f"  {str(path)!r}: no destination match")
        for path, error in failed:
            print(f"  {str(path)!r}: {error}")
        for error in source_errors:
            print(f"  scan error: {error}")
    return 1 if missing or failed or errors else 0


if __name__ == "__main__":
    sys.exit(main())