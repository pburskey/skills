---
name: media-deduplication
description: Verify organized media against source files and identify or quarantine exact destination duplicates.
---

# Media deduplication

After organization, confirm the source and destination directories with the user. Run the standalone Python 3 script read-only first:

```bash
python3 /path/to/media-deduplication/scripts/media_deduplicate.py --source "/path/to/source" --dest "/path/to/destination"
```

Review every `ACCOUNTED`, `MISSING`, `UNREADABLE`, `DUPLICATE`, and `ERROR` result and the summary. Exit status 0 means all supported source files were accounted for and no errors occurred; 1 means missing files or errors; 2 means invalid paths or arguments. Duplicates alone do not cause failure.

Only after explicit user approval, optionally quarantine duplicate destination files:

```bash
python3 /path/to/media-deduplication/scripts/media_deduplicate.py --source "/path/to/source" --dest "/path/to/destination" --quarantine "/path/to/quarantine"
```

`--quarantine` must name an existing directory separate from both trees, on the same filesystem as the duplicates, with hard-link support. The script retains one destination copy per exact content group within each album scope and links each duplicate into quarantine under a unique name before removing its destination name. Multiply linked duplicates are refused to avoid modifying source hard-link metadata. It never deletes quarantine files. If verification reports missing files or errors, quarantine is skipped; if a quarantine operation fails, later operations stop and earlier ones remain quarantined. Inspect and restore from quarantine manually if needed. No source file is modified.

Supported extensions, case-insensitively: JPG, JPEG, PNG, WEBP, TIF, TIFF, HEIC, HEIF, CR3, MP4, MOV, MKV, AVI, M4V, 3GP, GIF. All matching files are included, including housekeeping directories; other extensions are ignored. Matching uses size and SHA-256 for indexing followed by byte-for-byte comparison, regardless of filename or extension, and requires the same album scope. The scope is the ordered tuple of directory components relative to the respective source or destination root, excluding decimal components and valid date folders using the organizer's rules. Thus the same album across years shares a scope, while distinct albums and the empty non-album scope remain separate. The reusable `album_scope(file_path, root)` function exposes this rule; archiving maintains its own verification and is not changed by this script's index. It does not detect visually similar, transcoded, or metadata-modified media. A destination nested within source is excluded from the source scan; source inside destination is rejected. Symlinked directory paths are rejected; encountered symlink directories or supported symlink files are reported as errors and never followed.

Run only while both trees and quarantine are stable and trusted: concurrent renames, symlink substitution, mount changes, or edits can invalidate results or make path-based operations unsafe. The script checks for some changes but is not a defense against concurrent adversarial filesystem modifications. It uses POSIX `O_NOFOLLOW` and hard links; filesystem permissions and platform support apply. Back up important data before quarantine.