import argparse
import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


organizer = load_module("photo_organizer", ROOT / "media-organization/scripts/photo_organizer.py")
vision = load_module("analyze_image_subject_test", ROOT / "vision-analysis/scripts/analyze_image_subject.py")


class VisionTests(unittest.TestCase):
    def test_json_output_and_payload(self):
        response = Mock()
        response.json.return_value = {"message": {"content": "People"}}
        with tempfile.TemporaryDirectory() as temp:
            image = Path(temp) / "photo.png"
            Image.new("RGB", (5, 5)).save(image)
            output = io.StringIO()
            with patch.object(vision.requests, "post", return_value=response) as post, contextlib.redirect_stdout(output):
                result = vision.main([str(image), "--json", "--ollama-url", "http://example/"])
        self.assertEqual(result, 0)
        self.assertEqual(json.loads(output.getvalue()), {"category": "People"})
        self.assertEqual(post.call_args.args[0], "http://example/api/chat")
        self.assertTrue(post.call_args.kwargs["json"]["messages"][0]["images"][0])

    def test_failure_does_not_output_category(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            result = vision.main(["/nonexistent/image.jpg", "--json"])
        self.assertEqual(result, 1)
        self.assertEqual(output.getvalue(), "")

    def test_retry_and_categories(self):
        response = Mock()
        response.json.return_value = {"message": {"content": "Landscape"}}
        with tempfile.TemporaryDirectory() as temp:
            image = Path(temp) / "photo.jpg"
            Image.new("RGB", (2, 2)).save(image)
            args = argparse.Namespace(ollama_url=vision.OLLAMA_URL, model=vision.VISION_MODEL, timeout=180, retries=2)
            with patch.object(vision.requests, "post", side_effect=[vision.requests.ConnectionError("offline"), response]), patch.object(vision.time, "sleep"), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(vision.classify_image_with_ollama(image, args), "Landscapes")


class OrganizerTests(unittest.TestCase):
    def test_duplicates_are_scoped_to_album(self):
        with tempfile.TemporaryDirectory() as temp:
            source, dest = Path(temp) / "source", Path(temp) / "dest"
            for name in ("2020/2020_01/a.gif", "2021/2021_02/b.gif",
                         "2020/Trip/a.gif", "2021/Trip/b.gif", "2020/Other/a.gif"):
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"same")
            args = organizer.build_arg_parser().parse_args(["--source", str(source), "--dest", str(dest)])
            with patch.object(organizer, "get_media_date", return_value=(datetime(2022, 6, 3), "test")), contextlib.redirect_stdout(io.StringIO()):
                args.dry_run = True
                self.assertEqual(organizer.organize_media(args), 0)
                self.assertFalse(dest.exists())
                args.dry_run = False
                self.assertEqual(organizer.organize_media(args), 0)
                self.assertEqual(organizer.organize_media(args), 0)
            self.assertEqual(len(list(dest.rglob("*.gif"))), 3)
            for folder in ("2022/2022_06", "2022/Trip", "2022/Other"):
                self.assertEqual(len(list((dest / folder).glob("*.gif"))), 1)

    def test_unsupported_files_are_summarized_in_both_modes(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source"
            dest = source / "organized"
            source.mkdir()
            for name in ("one.RAW", "two.raw", "noextension", "photo.gif", "._sidecar.raw", "@eaDir/hidden.raw", "organized/existing.raw"):
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(name.encode())
            args = organizer.build_arg_parser().parse_args(["--source", str(source), "--dest", str(dest)])
            for dry_run in (True, False):
                args.dry_run = dry_run
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(organizer.organize_media(args), 0)
                text = output.getvalue()
                self.assertIn("Unsupported files skipped: 3", text)
                self.assertIn(".raw: 2", text)
                self.assertIn("(no extension): 1", text)

    def test_cr3_and_3gp_copy_and_deduplicate(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source"
            dest = Path(temp) / "dest"
            source.mkdir()
            (source / "photo.CR3").write_bytes(b"raw photo")
            (source / "video.3GP").write_bytes(b"video")
            args = organizer.build_arg_parser().parse_args(["--source", str(source), "--dest", str(dest)])
            with patch.object(organizer, "get_video_date", return_value=None), contextlib.redirect_stdout(io.StringIO()):
                args.dry_run = True
                self.assertEqual(organizer.organize_media(args), 0)
                self.assertFalse(dest.exists())
                args.dry_run = False
                self.assertEqual(organizer.organize_media(args), 0)
                self.assertEqual(organizer.organize_media(args), 0)
            self.assertEqual([p.read_bytes() for p in dest.rglob("*.cr3")], [b"raw photo"])
            self.assertEqual([p.read_bytes() for p in dest.rglob("*.3gp")], [b"video"])

    def test_new_formats_use_expected_date_readers(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "file"
            path.write_bytes(b"data")
            date = datetime(2022, 6, 3)
            with patch.object(organizer, "get_exif_date", return_value=date) as exif, patch.object(organizer, "get_video_date", return_value=date) as video:
                self.assertEqual(organizer.get_media_date(path, ".cr3"), (date, "EXIF"))
                self.assertEqual(organizer.get_media_date(path, ".3gp"), (date, "video metadata"))
                exif.assert_called_once_with(path)
                video.assert_called_once_with(path)

    def test_date_folder_recognition(self):
        for name in ("2020", "2020_05", "2020-05-04", "2020.5.4", "20200504"):
            with self.subTest(name=name):
                self.assertTrue(organizer.is_date_folder(name))
        for name in ("Trip 2020", "2020_13", "2020-02-30", "2020 Holiday"):
            with self.subTest(name=name):
                self.assertFalse(organizer.is_date_folder(name))

    def test_numeric_folders_are_not_albums(self):
        source = Path("/source")
        for path, expected in (
            ("2020/02/3/photo.jpg", ()),
            ("2020/02/Trip/3/Day 1/photo.jpg", ("Trip", "Day 1")),
            ("2020/2020_13/Trip/photo.jpg", ("2020_13", "Trip")),
        ):
            with self.subTest(path=path):
                self.assertEqual(organizer.album_parts(source / path, source), expected)

    def test_album_paths_and_dated_folders(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source"
            dest = Path(temp) / "dest"
            for path, content in {
                "2020/02/Trip/3/Day One/a.gif": b"a",
                "2020-05-04/02/b.gif": b"b",
                "loose.gif": b"c",
            }.items():
                media = source / path
                media.parent.mkdir(parents=True, exist_ok=True)
                media.write_bytes(content)
            args = organizer.build_arg_parser().parse_args(["--source", str(source), "--dest", str(dest)])
            with patch.object(organizer, "get_media_date", return_value=(datetime(2022, 6, 3), "test")), contextlib.redirect_stdout(io.StringIO()):
                args.dry_run = True
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(organizer.organize_media(args), 0)
                self.assertIn(str(dest / "2022/Trip/Day One/2022_06_03-00_00_00.gif"), output.getvalue())
                self.assertIn(str(dest / "2022/2022_06/2022_06_03-00_00_00_1.gif"), output.getvalue())
                self.assertFalse(dest.exists())
                args.dry_run = False
                self.assertEqual(organizer.organize_media(args), 0)
            self.assertEqual(len(list((dest / "2022/Trip/Day One").glob("*.gif"))), 1)
            self.assertEqual(len(list((dest / "2022/2022_06").glob("*.gif"))), 2)
    def test_copy_deduplicate_and_dry_run(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source"
            dest = Path(temp) / "dest"
            source.mkdir()
            Image.new("RGB", (3, 3)).save(source / "photo.jpg")
            args = organizer.build_arg_parser().parse_args(["--source", str(source), "--dest", str(dest), "--dry-run"])
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(organizer.organize_media(args), 0)
                self.assertFalse(dest.exists())
                args.dry_run = False
                self.assertEqual(organizer.organize_media(args), 0)
                self.assertEqual(len(list(dest.rglob("*.jpg"))), 1)
                self.assertRegex(next(dest.rglob("*.jpg")).name, r"^\d{4}_\d{2}_\d{2}-\d{2}_\d{2}_\d{2}\.jpg$")
                self.assertEqual(organizer.organize_media(args), 0)
                self.assertEqual(len(list(dest.rglob("*.jpg"))), 1)

    def test_photos_organize_without_vision_service(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source"
            dest = Path(temp) / "dest"
            source.mkdir()
            Image.new("RGB", (3, 3)).save(source / "photo.jpg")
            args = organizer.build_arg_parser().parse_args(["--source", str(source), "--dest", str(dest)])
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(organizer.organize_media(args), 0)
            self.assertEqual(len(list(dest.rglob("*.jpg"))), 1)
            self.assertFalse(hasattr(organizer, "classify_image_with_ollama"))

    def test_existing_legacy_file_is_deduplicated(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source"
            dest = Path(temp) / "dest"
            source.mkdir()
            dest.mkdir()
            (source / "video.mp4").write_bytes(b"same video")
            (dest / "old_Videos.mp4").write_bytes(b"same video")
            args = organizer.build_arg_parser().parse_args(["--source", str(source), "--dest", str(dest)])
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(organizer.organize_media(args), 0)
            self.assertEqual(len(list(dest.rglob("*.mp4"))), 1)


if __name__ == "__main__":
    unittest.main()