import contextlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("media_archive", ROOT / "media-archiving/scripts/media_archive.py")
archive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(archive)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source, self.dest, self.archive = (self.root / name for name in ("source", "dest", "archive"))
        for directory in (self.source, self.dest, self.archive):
            directory.mkdir()

    def run_archive(self, *extra):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = archive.main(["--source", str(self.source), "--dest", str(self.dest),
                                   "--archive", str(self.archive), *extra])
        return result, output.getvalue()

    def test_empty_source_directories_removed_only_on_execute(self):
        nested = self.source / "album" / "nested"
        nested.mkdir(parents=True)
        (nested / "photo.jpg").write_bytes(b"photo")
        (self.dest / "album" / "nested").mkdir(parents=True)
        (self.dest / "album" / "nested" / "photo.jpg").write_bytes(b"photo")
        (self.source / "already-empty" / "child").mkdir(parents=True)
        (self.source / "keep").mkdir()
        (self.source / "keep" / "notes.txt").write_bytes(b"notes")
        result, _ = self.run_archive()
        self.assertEqual(result, 0)
        self.assertTrue(nested.is_dir())
        self.assertTrue((self.source / "already-empty" / "child").is_dir())
        result, output = self.run_archive("--execute")
        self.assertEqual(result, 0)
        self.assertTrue(self.source.is_dir())
        self.assertFalse((self.source / "album").exists())
        self.assertFalse((self.source / "already-empty").exists())
        self.assertTrue((self.source / "keep" / "notes.txt").exists())
        self.assertIn("directories_removed=4", output)

    def test_directory_cleanup_failure_is_reported(self):
        (self.source / "empty").mkdir()
        with patch.object(archive.os, "rmdir", side_effect=PermissionError("denied")):
            result, output = self.run_archive("--execute")
        self.assertEqual(result, 1)
        self.assertIn("denied", output)
        self.assertTrue((self.source / "empty").is_dir())

    def test_preview_execute_missing_and_collision(self):
        (self.source / "album").mkdir()
        source = self.source / "album/photo.CR3"
        source.write_bytes(b"photo")
        (self.source / "missing.3gp").write_bytes(b"missing")
        (self.source / "notes.txt").write_bytes(b"ignored")
        (self.dest / "album").mkdir()
        (self.dest / "album" / "renamed.gif").write_bytes(b"photo")
        (self.archive / "album").mkdir()
        (self.archive / "album/photo.CR3").write_bytes(b"old")
        result, output = self.run_archive()
        self.assertEqual(result, 1)
        self.assertIn("would_archive=1", output)
        self.assertIn("unsupported .txt: 1", output)
        self.assertTrue(source.exists())
        result, output = self.run_archive("--execute")
        self.assertEqual(result, 1)
        self.assertIn("archived=1", output)
        self.assertIn("NOT ARCHIVED", output)
        self.assertFalse(source.exists())
        self.assertEqual((self.archive / "album/photo_1.CR3").read_bytes(), b"photo")
        self.assertEqual((self.archive / "album/photo.CR3").read_bytes(), b"old")
        self.assertTrue((self.source / "missing.3gp").exists())

    def test_album_scope_matches_across_dates_but_not_other_albums(self):
        for root, relative in ((self.source, "2020/01/Trip"),
                               (self.source, "2020/01/Other"),
                               (self.source, "2020/01"),
                               (self.dest, "2022/02/Trip")):
            (root / relative).mkdir(parents=True, exist_ok=True)
        matching = self.source / "2020/01/Trip/match.jpg"
        wrong_album = self.source / "2020/01/Other/missing.jpg"
        no_album = self.source / "2020/01/missing.jpg"
        for path in (matching, wrong_album, no_album, self.dest / "2022/02/Trip/copy.jpg"):
            path.write_bytes(b"identical")
        result, output = self.run_archive("--execute")
        self.assertEqual(result, 1)
        self.assertIn("matched=1", output)
        self.assertIn("missing=2", output)
        self.assertFalse(matching.exists())
        self.assertEqual((self.archive / "2020/01/Trip/match.jpg").read_bytes(), b"identical")
        self.assertEqual(wrong_album.read_bytes(), b"identical")
        self.assertEqual(no_album.read_bytes(), b"identical")

    def test_non_album_files_match_across_year_and_month(self):
        (self.source / "2020" / "01").mkdir(parents=True)
        (self.dest / "2022" / "02").mkdir(parents=True)
        source = self.source / "2020/01/photo.jpg"
        source.write_bytes(b"photo")
        (self.dest / "2022/02/copy.jpg").write_bytes(b"photo")
        result, output = self.run_archive("--execute")
        self.assertEqual(result, 0)
        self.assertIn("archived=1", output)
        self.assertFalse(source.exists())
        self.assertEqual((self.archive / "2020/01/photo.jpg").read_bytes(), b"photo")

    def test_hash_collision_does_not_match(self):
        (self.source / "a.jpg").write_bytes(b"aaa")
        (self.dest / "b.jpg").write_bytes(b"bbb")
        with patch.object(archive.dedup, "signature", return_value=(3, b"hash")):
            result, output = self.run_archive("--execute")
        self.assertEqual(result, 1)
        self.assertIn("missing=1", output)
        self.assertTrue((self.source / "a.jpg").exists())

    def test_copy_failure_leaves_source(self):
        source = self.source / "a.jpg"
        source.write_bytes(b"photo")
        (self.dest / "b.jpg").write_bytes(b"photo")
        with patch.object(archive.shutil, "copyfileobj", side_effect=OSError("copy failed")):
            result, output = self.run_archive("--execute")
        self.assertEqual(result, 1)
        self.assertIn("copy failed", output)
        self.assertEqual(source.read_bytes(), b"photo")
        self.assertEqual(list(self.archive.iterdir()), [])

    def test_delete_failure_keeps_verified_copy(self):
        source = self.source / "a.jpg"
        source.write_bytes(b"photo")
        (self.dest / "b.jpg").write_bytes(b"photo")
        with patch.object(archive.os, "unlink", side_effect=OSError("denied")):
            result, output = self.run_archive("--execute")
        self.assertEqual(result, 1)
        self.assertIn("verified archive retained", output)
        self.assertEqual(source.read_bytes(), b"photo")
        self.assertEqual((self.archive / "a.jpg").read_bytes(), b"photo")

    def test_symlink_and_overlapping_directories_rejected(self):
        (self.source / "link.jpg").symlink_to(self.dest / "x.jpg")
        result, output = self.run_archive("--execute")
        self.assertEqual(result, 1)
        self.assertIn("ERROR", output)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(archive.main(["--source", str(self.source), "--dest", str(self.dest),
                                           "--archive", str(self.source)]), 2)

    def test_verification_failure_never_deletes_source(self):
        source = self.source / "a.jpg"
        source.write_bytes(b"photo")
        (self.dest / "b.jpg").write_bytes(b"photo")
        original = archive.dedup.same_bytes
        def compare(left, right):
            return False if right.parent == self.archive else original(left, right)
        with patch.object(archive.dedup, "same_bytes", side_effect=compare):
            result, output = self.run_archive("--execute")
        self.assertEqual(result, 1)
        self.assertIn("archive copy does not match", output)
        self.assertTrue(source.exists())
        self.assertEqual(list(self.archive.iterdir()), [])


if __name__ == "__main__":
    unittest.main()