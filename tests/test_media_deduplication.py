import contextlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "media_deduplicate", ROOT / "media-deduplication/scripts/media_deduplicate.py"
)
dedup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dedup)


class DeduplicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.dest = self.root / "dest"
        self.quarantine = self.root / "quarantine"
        for path in (self.source, self.dest, self.quarantine):
            path.mkdir()

    def run_dedup(self, *extra):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = dedup.main(["--source", str(self.source), "--dest", str(self.dest), *extra])
        return result, output.getvalue()

    def put(self, root, name, data=b"photo"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_album_scope_matches_organizer_rules(self):
        cases = {
            "photo.jpg": (),
            "2020/05/2020_05/2020-05-04/2020.5.4/20200504/a.jpg": (),
            "2020/Trip/2021-06/Nested/123/a.jpg": ("Trip", "Nested"),
            "Trip/2020_13/2020-02-30/a.jpg": ("Trip", "2020_13", "2020-02-30"),
            "trip/a.jpg": ("trip",),
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(dedup.album_scope(self.source / path, self.source), expected)

    def test_verification_requires_same_scope_and_blocks_quarantine(self):
        self.put(self.source, "Trip/a.jpg")
        self.put(self.dest, "Other/a.jpg")
        self.put(self.dest, "Other/b.jpg")
        self.put(self.dest, "2020/01/a.jpg")
        result, output = self.run_dedup("--quarantine", str(self.quarantine))
        self.assertEqual(result, 1)
        self.assertIn("MISSING", output)
        self.assertIn("duplicates=1", output)
        self.assertIn("Quarantine skipped", output)
        self.assertEqual(len(list(self.dest.rglob("*.jpg"))), 3)
        self.assertEqual(list(self.quarantine.iterdir()), [])

    def test_quarantine_only_within_scope_across_years(self):
        for path in ("Trip/a.jpg", "Other/a.jpg", "a.jpg", "Trip/Nested/a.jpg"):
            self.put(self.source, path)
        paths = ["2020/Trip/a.jpg", "2021/Trip/b.jpg", "2022/Other/a.jpg",
                 "2020/01/a.jpg", "2021/02/b.jpg", "2020/Trip/Nested/a.jpg"]
        for path in paths:
            self.put(self.dest, path)
        result, output = self.run_dedup("--quarantine", str(self.quarantine))
        self.assertEqual(result, 0)
        self.assertEqual(output.count("ACCOUNTED"), 4)
        self.assertIn("duplicates=2", output)
        self.assertEqual(output.count("QUARANTINED"), 2)
        remaining = list(self.dest.rglob("*.jpg"))
        self.assertEqual({dedup.album_scope(p, self.dest) for p in remaining},
                         {(), ("Trip",), ("Other",), ("Trip", "Nested")})
        self.assertEqual(len(remaining), 4)
        self.assertEqual(len(list(self.quarantine.iterdir())), 2)

    def test_collision_comparison_is_scoped(self):
        self.put(self.source, "Trip/a.jpg", b"aaa")
        self.put(self.dest, "2020/Trip/a.jpg", b"bbb")
        self.put(self.dest, "2021/Trip/b.jpg", b"aaa")
        self.put(self.dest, "Other/a.jpg", b"aaa")
        with patch.object(dedup, "signature", return_value=(3, b"collision")):
            result, output = self.run_dedup()
        self.assertEqual(result, 0)
        self.assertIn("ACCOUNTED", output)
        self.assertIn("duplicates=0", output)

    def test_cr3_and_3gp_are_checked(self):
        for name in ("photo.CR3", "video.3GP"):
            (self.source / name).write_bytes(name.encode())
        result, output = self.run_dedup()
        self.assertEqual(result, 1)
        self.assertEqual(output.count("MISSING"), 2)
        for name in ("photo.CR3", "video.3GP"):
            (self.dest / name.lower()).write_bytes(name.encode())
        result, output = self.run_dedup()
        self.assertEqual(result, 0)
        self.assertEqual(output.count("ACCOUNTED"), 2)

    def test_read_only_then_quarantine(self):
        (self.source / "original.jpg").write_bytes(b"photo")
        (self.dest / "a.jpg").write_bytes(b"photo")
        (self.dest / "b.png").write_bytes(b"photo")
        result, output = self.run_dedup()
        self.assertEqual(result, 0)
        self.assertIn("ACCOUNTED", output)
        self.assertIn("DUPLICATE", output)
        self.assertEqual(len(list(self.dest.iterdir())), 2)
        result, output = self.run_dedup("--quarantine", str(self.quarantine))
        self.assertEqual(result, 0)
        self.assertIn("QUARANTINED", output)
        self.assertEqual(len(list(self.dest.iterdir())), 1)
        self.assertEqual(next(self.quarantine.iterdir()).read_bytes(), b"photo")
        self.assertEqual((self.source / "original.jpg").read_bytes(), b"photo")

    def test_missing_source_blocks_quarantine(self):
        (self.source / "missing.jpg").write_bytes(b"missing")
        for name in ("a.jpg", "b.jpg"):
            (self.dest / name).write_bytes(b"duplicate")
        result, output = self.run_dedup("--quarantine", str(self.quarantine))
        self.assertEqual(result, 1)
        self.assertIn("MISSING", output)
        self.assertEqual(len(list(self.dest.iterdir())), 2)
        self.assertEqual(list(self.quarantine.iterdir()), [])

    def test_hash_collision_does_not_count_as_duplicate_or_match(self):
        (self.source / "source.jpg").write_bytes(b"aaa")
        (self.dest / "a.jpg").write_bytes(b"bbb")
        (self.dest / "b.jpg").write_bytes(b"ccc")
        with patch.object(dedup, "signature", return_value=(3, b"collision")):
            result, output = self.run_dedup()
        self.assertEqual(result, 1)
        self.assertIn("MISSING", output)
        self.assertNotIn("DUPLICATE", output)

    def test_symlink_blocks_quarantine(self):
        (self.source / "link.jpg").symlink_to(self.dest / "a.jpg")
        (self.dest / "a.jpg").write_bytes(b"data")
        (self.dest / "b.jpg").write_bytes(b"data")
        result, output = self.run_dedup("--quarantine", str(self.quarantine))
        self.assertEqual(result, 1)
        self.assertIn("ERROR", output)
        self.assertEqual(len(list(self.dest.iterdir())), 2)


if __name__ == "__main__":
    unittest.main()