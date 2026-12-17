"""Offline tests for recheck.py (no speech or recognition model): python3 -m unittest discover tests"""
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import epub2audiobook as cli   # noqa: E402
import listen                  # noqa: E402
import recheck                 # noqa: E402
import script                  # noqa: E402

ANGRY = script.expressive_voice("bm_lewis", 0.9)
ENGINE = "kokoro:test"


def words(text):
    return [(" " + w, i * 0.4, i * 0.4 + 0.3) for i, w in enumerate(text.split())]


class FakeStudio:
    """Speaks by writing a tiny WAV and remembers, per WAV, what a listener would hear in it."""

    def __init__(self, takes=None):
        self.takes = takes or {}     # (voice, text) -> list of what each successive take sounds like
        self.heard = {}              # wav path -> text heard
        self.spoken = []

    def speak_all(self, jobs):
        for voice, speed, text, wav in jobs:
            self.spoken.append((voice, speed, text))
            queue = self.takes.get((voice, text))
            self.heard[wav] = queue.pop(0) if queue else text
            sf.write(str(wav), np.zeros(240, dtype=np.float32), 24000, subtype="PCM_16")

    def hear(self, path):
        return words(self.heard.get(path, ""))


class SoundEffectTests(unittest.TestCase):
    def test_repeated_noises_are_not_flagged(self):
        for text in ("Tsee Tsee Tsee!", "Cha cha cha!", "Peng! Peng! Peng!"):
            self.assertFalse(listen.flagged(listen.Sentence(text=text, voice="bm_george", heard=0.0)), text)
        self.assertTrue(listen.flagged(listen.Sentence(text="We are leaving now!", voice=ANGRY, heard=0.5)))


class NameAndRareWordTests(unittest.TestCase):
    """The false alarms in Martial World Part 02's check report."""

    def heard(self, text, said, names=()):
        ignore = listen.name_tokens(names)
        return listen.align([listen.Sentence(text=text, voice="bm_george")], words(said), 0.0, None, ignore)[0], ignore

    def test_names_and_made_up_words_are_not_counted(self):
        for text, said, names in (("Yan Mo said,", "said", ["Yan Mo"]),
                                  ("Thunderbolt Devilfire Bead?", "Thunderbolt Devil Fire Bead", []),
                                  ("Fatebound Heartcrush Bug?", "Fate bound heart crush bug", [])):
            sentence, ignore = self.heard(text, said, names)
            self.assertFalse(listen.flagged(sentence, ignore), text)

    def test_real_clipping_is_still_flagged(self):
        sentence, ignore = self.heard("You court death!", "death")
        self.assertTrue(listen.flagged(sentence, ignore))


class RetakeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def job(self, voice, speed, text):
        return voice, speed, text, recheck.audio.chunk_path(self.dir, ENGINE, voice, speed, text)

    def test_line_that_is_fine_alone_is_left_alone(self):
        studio = FakeStudio()
        job = self.job("bm_george", 0.95, "Qin Xingxuan asked Tie Feng quietly.")
        studio.speak_all([job])
        kept, action, heard = recheck.fix_sentence(studio.hear, studio.speak_all, job, ENGINE, self.dir, set())
        self.assertEqual((kept, action, heard), (job, "fine on its own", 1.0))
        self.assertEqual(len(studio.spoken), 1)

    def test_clipped_emotional_line_gets_a_new_take(self):
        text = "Tie him up right now!"
        studio = FakeStudio({(ANGRY, text): ["up", "up", "Tie him up right now!"]})
        job = self.job(ANGRY, 1.0, text)
        studio.speak_all([job])
        kept, action, _ = recheck.fix_sentence(studio.hear, studio.speak_all, job, ENGINE, self.dir, set())
        self.assertEqual((kept, action), (job, "new Chatterbox take"))

    def test_kokoro_says_it_when_chatterbox_keeps_clipping(self):
        text = "Very good indeed, brother!"
        studio = FakeStudio({(ANGRY, text): ["good indeed"] * 3})
        job = self.job(ANGRY, 1.0, text)
        studio.speak_all([job])
        kept, action, heard = recheck.fix_sentence(studio.hear, studio.speak_all, job, ENGINE, self.dir, set())
        self.assertEqual((kept[0], kept[1], action, heard), ("bm_lewis", 1.0, "Kokoro instead", 1.0))
        self.assertEqual([v for v, _, _ in studio.spoken], [ANGRY, ANGRY, ANGRY, "bm_lewis"])

    def test_still_wrong_keeps_the_calm_whole_line(self):
        text = "We are leaving this place!"
        studio = FakeStudio({(ANGRY, text): ["We are"] * 3, ("bm_lewis", text): ["leaving"]})
        job = self.job(ANGRY, 1.0, text)
        studio.speak_all([job])
        kept, action, _ = recheck.fix_sentence(studio.hear, studio.speak_all, job, ENGINE, self.dir, set())
        self.assertEqual((kept[0], action), ("bm_lewis", "still wrong"))

    def test_kokoro_line_gets_one_take_at_another_speed(self):
        text = "Wang Yanfeng lost the duel."
        studio = FakeStudio({("bm_george", text): ["duel"]})
        job = self.job("bm_george", 0.95, text)
        studio.speak_all([job])
        kept, action, _ = recheck.fix_sentence(studio.hear, studio.speak_all, job, ENGINE, self.dir, set())
        self.assertEqual(action, "Kokoro retake")
        self.assertAlmostEqual(kept[1], 0.95 * recheck.KOKORO_RETAKE_SPEED)


class ChapterTests(unittest.TestCase):
    def test_checked_chapter_is_fixed_saved_and_cleaned_up(self):
        plan = [("bm_george", 0.95, "Chapter one hundred and one."), 1500,
                (ANGRY, 1.0, "Tie him up right now!"), 600,
                ("bm_george", 0.95, "Tsee Tsee Tsee!"), 600]
        with tempfile.TemporaryDirectory() as tmp:
            work, chunks = Path(tmp) / "work", Path(tmp) / "chunks"
            work.mkdir()
            chunks.mkdir()
            studio = FakeStudio({(ANGRY, "Tie him up right now!"): ["up", "up", "Tie him up right now!"]})
            chapter_heard = {}

            def encode(pieces, out, bitrate):   # what the chapter sounds like: its takes in order
                chapter_heard[out] = " ".join(studio.heard[p] for p in pieces if not isinstance(p, int)
                                              and "Tsee" not in str(studio.heard[p]))
                out.write_bytes(b"m4a")

            def hear(path):
                return words(chapter_heard[path]) if path in chapter_heard else studio.hear(path)

            out = work / "ch00101-abc.m4a"
            with mock.patch.object(recheck.audio, "encode_chapter", encode):
                fixes = recheck.build_checked_chapter(hear, studio.speak_all, ENGINE, 101, plan, out, chunks,
                                                      work, set(), "64k")
            self.assertTrue(out.exists())
            self.assertFalse(list(work.glob("*.draft.m4a")))
            self.assertEqual([(f.action, f.fixed) for f in fixes], [("new Chatterbox take", True)])
            self.assertFalse(list(chunks.glob("*.wav")))
            with zipfile.ZipFile(recheck.sentences_path(work, 101)) as z:
                self.assertEqual(sorted(n for n in z.namelist() if n.endswith(".flac")),
                                 ["0001.flac", "0002.flac", "0003.flac"])
                saved = json.loads(z.read("plan.json"))
                heard = json.loads(z.read("heard.json"))
            self.assertEqual([w.strip() for w, _, _ in heard], "Chapter one hundred and one. Tie him up right now!".split())
            self.assertEqual([item.get("pause_ms") or item["file"] for item in saved],
                             ["0001.flac", 1500, "0002.flac", 600, "0003.flac", 600])
            self.assertEqual(recheck.chapter_fixes(work, 101)[0].text, "Tie him up right now!")

    def test_line_fine_on_its_own_keeps_the_chapter_words(self):
        """Part 04's first chapter: the only flagged line was fine on its own, so nothing was re-encoded,
        and the words heard in the chapter must still be what is saved (not that line's share)."""
        plan = [("bm_george", 0.95, "Lin Ming walked into the great hall slowly."), 600]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            studio = FakeStudio()

            def hear(path):   # the chapter is misheard; the line alone is clear
                return words("Lin Ming") if path.suffix == ".m4a" else studio.hear(path)

            with mock.patch.object(recheck.audio, "encode_chapter", lambda p, out, b: out.write_bytes(b"m4a")):
                fixes = recheck.build_checked_chapter(hear, studio.speak_all, ENGINE, 301, plan, work / "ch00301-x.m4a",
                                                      work, work, set(), "64k")
            self.assertEqual([f.action for f in fixes], ["fine on its own"])
            with zipfile.ZipFile(recheck.sentences_path(work, 301)) as z:
                self.assertEqual([w.strip() for w, _, _ in json.loads(z.read("heard.json"))], ["Lin", "Ming"])

    def test_part_archive_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            chapter = work / "ch00101-abc.m4a"
            chapter.write_bytes(b"m4a")
            with zipfile.ZipFile(recheck.sentences_path(work, 101), "w") as z:
                z.writestr("0001.flac", b"flac")
                z.writestr("plan.json", "[]")
                z.writestr("heard.json", json.dumps([[" Halt!", 0.5, 0.9]]))
                z.writestr("check.json", json.dumps([vars(recheck.Fix(101, "Halt!", ANGRY, 0.2, "still wrong",
                                                                     0.4, "bm_lewis"))]))
            fixes = recheck.chapter_fixes(work, 101)
            report = recheck.report_text("Martial World - Part 02.m4b", fixes, 1)
            self.assertIn("1 lines flagged, 0 fixed or fine, 1 still to listen to", report)
            self.assertIn("[ch 101] still wrong: 20% -> 40% heard  Halt!", report)
            archive = work / "Martial World - Part 02 - chapters.zip"
            recheck.archive_part([chapter], [101], work, archive)
            with zipfile.ZipFile(archive) as z:
                self.assertEqual(sorted(z.namelist()), ["chapters/ch00101-abc.m4a", "sentences/ch00101/0001.flac",
                                                        "sentences/ch00101/check.json", "sentences/ch00101/heard.json",
                                                        "sentences/ch00101/plan.json"])
            self.assertFalse(chapter.exists())
            self.assertFalse(recheck.sentences_path(work, 101).exists())
            self.assertEqual(recheck.saved_heard(archive, 101, 600.0), [(" Halt!", 600.5, 600.9)])
            self.assertIsNone(recheck.saved_heard(archive, 102, 0.0))
            self.assertIsNone(recheck.saved_heard(work / "missing.zip", 101, 0.0))

    def test_finish_part_without_archive_deletes_chapters(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            chapter = work / "ch00001-abc.m4a"
            chapter.write_bytes(b"m4a")
            args = SimpleNamespace(check=False, keep_work=False, archive=False)
            cli.finish_part(args, work / "Book - Part 1.m4b", [chapter], range(1, 2), work)
            self.assertFalse(chapter.exists())
            self.assertFalse(list(work.glob("*.zip")))


class ArgvTests(unittest.TestCase):
    def test_commands_take_their_own_argv(self):
        """A notebook runs two commands side by side (record one part, script the next), so neither may
        read the shared sys.argv."""
        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / "Book.epub"
            book.write_bytes(b"x")
            with mock.patch.object(sys, "argv", ["epub2audiobook.py", "check", "other.epub"]):
                args = cli.parse_args(["script", str(book), "--chapters", "301-400"])
        self.assertEqual((args.command, args.epub.name, args.chapters), ("script", "Book.epub", "301-400"))


class SelectedPartsTests(unittest.TestCase):
    def test_part_option_picks_one_part(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("Book - Part 1.m4b", "Book - Part 2.m4b", "Book - Part 2 - chapters.zip"):
                (Path(tmp) / name).write_bytes(b"x")
            args = SimpleNamespace(epub=Path(tmp) / "Book.epub", part=2)
            self.assertEqual({k: v.name for k, v in cli.selected_parts(args, Path(tmp)).items()},
                             {2: "Book - Part 2.m4b"})
            args.part = None
            self.assertEqual(sorted(cli.selected_parts(args, Path(tmp))), [1, 2])


if __name__ == "__main__":
    unittest.main()
