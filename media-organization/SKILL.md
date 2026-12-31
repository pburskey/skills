---
name: media-organization
description: Organize photos and videos by capture date and preserve albums. Use when users want to sort a media library into dated folders.
---

# Media organization

Use `scripts/photo_organizer.py` to copy media into a dated library. Photo subject analysis is not performed.

## Workflow

1. Confirm the source and destination directories with the user.
2. Check prerequisites:
   - Python with `Pillow`
   - `pillow-heif` for HEIC/HEIF image support
   - `ffprobe` for video capture metadata (optional)

   Ask before installing packages.

3. Preview the changes first:

   ```bash
   python3 /path/to/media-organization/scripts/photo_organizer.py --source "/path/to/source" --dest "/path/to/destination" --dry-run
   ```

4. Review the preview with the user, including unsupported file counts by extension. With permission, run the same command without `--dry-run` to copy the files.
5. After the copy attempt, run the sibling `media-deduplication` skill with the same source and destination, even if organization reported errors. Review missing files and errors; only quarantine destination duplicates with explicit user approval, as described in that skill. Verification covers supported extensions only, not unsupported files. Never treat a dry run as a completed copy.

## Behavior and options

- Photos, videos, and GIFs are copied, not moved; duplicates are skipped using content hashes.
- Supported extensions are case-insensitive: `.jpg`, `.jpeg`, `.png`, `.webp`, `.tif`, `.tiff`, `.heic`, `.heif`, `.cr3`, `.mp4`, `.mov`, `.mkv`, `.avi`, `.m4v`, `.3gp`, and `.gif`.
- Unsupported source files are not copied; the summary reports their total and counts by extension, including files with no extension. Housekeeping files and directories and a destination nested within the source are excluded from these counts. Unsupported files do not cause a nonzero exit status.
- Files are named `<YYYY_MM_DD-HH_MM_SS>[_N].<ext>`. Source subdirectories that are neither numeric nor dates are preserved as nested albums under `<destination>/<capture year>/<album path>`; without an album, files go under `<destination>/<YYYY>/<YYYY_MM>`. The source root itself is not an album.
- Purely numeric folder names (such as `02` or `3`) and recognized date folders are omitted from album paths, even if they were intended as albums. Date folders include numeric year-month or year-month-day with `-`, `_`, or `.` separators; other names are treated as albums.
- Deduplication is scoped: non-album files are checked against other non-album files, and album files only against the same full album path, ignoring date and numeric folders. Identical content is retained across different albums and between albums and month folders; identical files within one scope are skipped, including on reruns. The organizer uses MD5 hashes, not byte-by-byte comparisons.
- Existing copies are not relocated when album-path rules change; rerunning can add a missing copy in its correct album scope but does not remove copies elsewhere. An album name used as the source root is not part of its scope.
- Capture dates come from EXIF or video metadata, falling back to modification time. `ffprobe` is needed for video metadata.
- CR3 raw photos and 3GP videos are supported. CR3 files are copied even if Pillow cannot read their EXIF; in that case their modification time is used.
- HEIC/HEIF require `pillow-heif`; without it, those files are skipped.
- No photos are sent to a vision service; use the sibling `vision-analysis` skill for subject classification.