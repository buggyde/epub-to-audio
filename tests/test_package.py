"""Offline tests for package.py and the cast summary: python3 -m unittest discover tests"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import package   # noqa: E402
import script    # noqa: E402

INFO = package.BookInfo(title="Martial World", author="Cocooned Cow", translator="hyorinmaru",
                        description="A youth finds a strange cube.", year="2013")


class PackageTests(unittest.TestCase):
    def test_part_labels(self):
        self.assertEqual(package.part_label(1, 23, 1, 100), "Part 01 - Chapters 1-100")
        self.assertEqual(package.part_label(3, 120, 201, 300), "Part 003 - Chapters 201-300")
        self.assertEqual(package.part_label(1, 1, 7, 7), "Chapter 7")

    def test_tags_name_the_author_narrator_series_and_part(self):
        tags = package.book_tags(INFO, 2, 23, 101, 200)
        self.assertEqual(tags["title"], "Martial World - Part 02 - Chapters 101-200")
        self.assertEqual((tags["artist"], tags["album"], tags["track"]), ("Cocooned Cow", "Martial World", "2/23"))
        self.assertEqual(tags["composer"], package.DEFAULT_NARRATOR)
        self.assertEqual(tags["grouping"], "Martial World #2")
        self.assertEqual((tags["date"], tags["description"]), ("2013", "A youth finds a strange cube."))
        self.assertNotIn("date", package.book_tags(package.BookInfo("T", "A"), 1, 1, 1, 5))

    def test_library_folder_is_author_series_part_and_safe(self):
        info = package.BookInfo(title='Odd: "Book"?', author="A/B")
        folder = package.library_folder("/lib", info, 1, 2, 1, 100)
        self.assertEqual(folder.parts[-3:], ("AB", "Odd Book", "Part 01 - Chapters 1-100"))

    def test_opf_has_series_number_and_escapes(self):
        opf = package.opf_text(package.BookInfo(title="Tom & Jerry", author="X", series="Cartoons"), 4, 9)
        self.assertIn("Tom &amp; Jerry", opf)
        self.assertIn('content="Cartoons"', opf)
        self.assertIn('calibre:series_index" content="4"', opf)

    def test_find_parts_skips_test_ranges(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("Martial World - Part 01.m4b", "Martial World - Part 02.m4b",
                         "Martial World - Part 01 - chapter 1.m4b", "Other - Part 01.m4b"):
                (Path(tmp) / name).write_bytes(b"")
            self.assertEqual({k: v.name for k, v in package.find_parts(tmp, "Martial World").items()},
                             {1: "Martial World - Part 01.m4b", 2: "Martial World - Part 02.m4b"})


class CastSummaryTests(unittest.TestCase):
    def test_counts_lines_chapters_and_flags_shared_and_wrong_gender_voices(self):
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp)
            line = lambda who, sex: {"speaker": who, "gender": sex, "text": "x"}
            (scripts / "ch00001-aaa.json").write_text(json.dumps(
                [line("Lin Ming", "male"), line("Lin Ming", "male"), line("Sister Lan", "female"),
                 {"speaker": script.NARRATOR, "text": "y"}]))
            (scripts / "ch00003-bbb.json").write_text(json.dumps([line("Lin Ming", "male"), line("Hong Xi", "male")]))
            cast = {script.speaker_key(n): (n, v) for n, v in
                    [(script.NARRATOR, "bm_george"), ("Lin Ming", "bm_fable"), ("Hong Xi", "bm_fable"),
                     ("Sister Lan", "am_adam")]}
            rows = script.cast_summary(cast, scripts)
            self.assertEqual(rows[0], ("Lin Ming", "bm_fable", "male", "male", 3, 1, 3))
            self.assertEqual(len(script.cast_summary(cast, scripts, range(3, 4))), 2)   # chapter 3 only
            text = script.format_cast_summary(rows)
            self.assertIn("Sister Lan", text)
            self.assertIn("(voice is the wrong gender)", text)
            self.assertIn("bm_fable: Lin Ming, Hong Xi", text)


if __name__ == "__main__":
    unittest.main()
