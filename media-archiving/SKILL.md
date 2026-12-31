---
name: media-archiving
description: Archive source media only after verifying exact copies exist in a destination library.
---

# Media archiving

Confirm the source, destination, and archive directories with the user. All three must already exist and be separate, non-overlapping directories. Do not use symlinks in directory paths or within the trees. Run only on stable, trusted trees; concurrent changes or adversarial filesystem modifications can make path-based operations unsafe.

The script requires Python 3, POSIX `O_NOFOLLOW` support, and the sibling `media-deduplication/scripts/media_deduplicate.py` module. Back up important files before archiving.

First run the read-only preview:

```bash
python3 media-archiving/scripts/media_archive.py --source "/path/to/source" --dest "/path/to/destination" --archive "/path/to/archive"
```

Review the results and summary with the user. Only after explicit user approval, run the same command with `--execute`:

```bash
python3 media-archiving/scripts/media_archive.py --source "/path/to/source" --dest "/path/to/destination" --archive "/path/to/archive" --execute
```

The script recursively compares supported source and destination files by exact content and album scope, regardless of filename. Album scope is the tuple of nonnumeric, non-date directory components relative to each root; date and year folders are ignored, so the same album across years has the same scope. Files outside albums have an empty scope and only match other files with an empty scope. Supported extensions are case-insensitive: JPG, JPEG, PNG, WEBP, TIF, TIFF, HEIC, HEIF, CR3, MP4, MOV, MKV, AVI, M4V, 3GP, and GIF. Unsupported files are summarized, not archived.

Matched source files are archived under their source-relative paths. Existing archive files are preserved; collisions receive suffixes. In execute mode, each archive copy is verified before its source file is deleted. Unmatched files and errors are reported, and missing matches or errors cause a nonzero exit status. Source files affected by failures remain unchanged; do not assume an unsuccessful run undoes earlier successful operations.

After an execute run, empty source subdirectories are removed bottom-up, including directories that were already empty; the source root is retained. Non-empty directories, including those containing unsupported or unarchived files, remain. Cleanup is skipped if the initial scan or destination indexing fails. The summary reports removed directories and cleanup errors; cleanup errors cause a nonzero exit status. Preview does not remove directories. Approval to execute includes this cleanup.

The script blocks all archiving if a tree scan or destination indexing fails. A failed source deletion leaves the verified archive copy in place and reports its path. Archiving copies file contents but does not preserve filesystem timestamps or permissions.