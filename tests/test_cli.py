"""Offline tests for epub2audiobook's casting glue: python3 -m unittest discover tests"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import epub2audiobook as cli         # noqa: E402
import script                        # noqa: E402
from test_script import FakeClient   # noqa: E402


class CastTests(unittest.TestCase):
    def test_fallback_models_list(self):
        args = SimpleNamespace(llm_model="a", llm_fallback=" b, a,c ,")
        self.assertEqual(cli.llm_models(args), ["a", "b", "c"])
        self.assertEqual(cli.llm_models(SimpleNamespace(llm_model="a", llm_fallback="")), ["a"])

    def test_series_cast_is_shared_when_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / "Martial Peak 2.epub"
            args = SimpleNamespace(epub=book, cast=None)
            self.assertEqual(cli.cast_path_for(args).name, "Martial Peak 2.cast.txt")
            (Path(tmp) / cli.SERIES_CAST).write_text("")
            self.assertEqual(cli.cast_path_for(args).name, cli.SERIES_CAST)
            args.cast = Path(tmp) / "mine.txt"
            self.assertEqual(cli.cast_path_for(args), args.cast)

    def test_same_chapter_alias_shares_a_voice(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.cast.txt"
            lines = [{"speaker": "Lord Cui", "gender": "male", "text": "Wake up."},
                     {"speaker": "Lord of Cui Palace", "gender": "male", "text": "Hm."},
                     {"speaker": "Unknown male", "gender": "male", "text": "Faster!"}]
            client = FakeClient(json.dumps({"Lord of Cui Palace": {"same_as": "Lord Cui", "gender": "male"}}))
            cli.keep_voices(client, ["m"], {}, path, lines, "bm_george")
            cast = script.load_cast(path)
            self.assertEqual(cast[script.speaker_key("Lord of Cui Palace")][1], "Lord Cui")
            self.assertEqual(script.voice_for(cast, "Lord of Cui Palace"), script.voice_for(cast, "Lord Cui"))
            self.assertNotEqual(script.voice_for(cast, "Lord Cui"), "bm_george")

    def test_returning_character_keeps_voice_in_next_chapter(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.cast.txt"
            cli.keep_voices(FakeClient(), ["m"], {}, path, [{"speaker": "Ji Ning", "text": "Hi."}], "bm_george")
            first = script.voice_for(script.load_cast(path), "Ji Ning")
            cast = script.load_cast(path)
            cli.keep_voices(FakeClient(json.dumps({"Yu Wei": {"same_as": None, "gender": "female"}})), ["m"], cast, path,
                            [{"speaker": "Yu Wei", "gender": "female", "text": "Yes."},
                             {"speaker": "JI NING", "text": "No."}], "bm_lewis")
            cast = script.load_cast(path)
            self.assertEqual(script.voice_for(cast, "Ji Ning"), first)
            self.assertEqual(script.voice_for(cast, script.NARRATOR), "bm_george")   # first narrator stays
            self.assertEqual(script.voice_gender(script.voice_for(cast, "Yu Wei")), "female")
            self.assertIn("Yu Wei = bf_", path.read_text())
            self.assertIn("# female", path.read_text())

    def test_llm_decides_gender_when_lines_dont(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.cast.txt"
            client = FakeClient(json.dumps({"Su Yan": {"same_as": None, "gender": "female"}}))
            cli.keep_voices(client, ["m"], {}, path, [{"speaker": "Su Yan", "gender": "unknown", "text": "Go."}],
                            "bm_george")
            self.assertEqual(script.voice_gender(script.voice_for(script.load_cast(path), "Su Yan")), "female")


class ExpressiveDialogueTests(unittest.TestCase):
    def test_emotional_jobs_go_to_chatterbox_in_the_characters_copied_voice(self):
        kokoro_jobs, chatterbox_jobs, loads = [], [], []

        class FakeSpeaker:
            def __init__(self, device):
                loads.append(device)

            def speak(self, reference, exaggeration, text, wav):
                chatterbox_jobs.append((reference.name, exaggeration, text, wav))

        with tempfile.TemporaryDirectory() as tmp:
            refs = Path(tmp) / "voices"
            speak = cli.with_expressive_dialogue(kokoro_jobs.extend, refs, "cuda", FakeSpeaker)
            speak([("bm_george", 0.95, "He looked up.", "a.wav")])
            self.assertEqual(loads, [])                                  # no emotion: Chatterbox not loaded
            speak([("bm_george", 0.95, "He looked up.", "b.wav"),
                   (script.expressive_voice("bm_lewis", 0.9), 1.0, "Get out!", "c.wav"),
                   (script.expressive_voice("bm_lewis", 0.7), 1.0, "Please...", "d.wav")])
            self.assertEqual(loads, ["cuda"])
            self.assertEqual([job[2] for job in kokoro_jobs],            # narration, then Lewis's reference clip
                             ["He looked up.", "He looked up.", cli.audio.REFERENCE_TEXT])
            self.assertEqual(kokoro_jobs[-1][0], "bm_lewis")
            self.assertEqual(chatterbox_jobs, [("ref-bm_lewis.wav", 0.9, "Get out!", "c.wav"),
                                               ("ref-bm_lewis.wav", 0.7, "Please...", "d.wav")])
            speak([(script.expressive_voice("bm_lewis", 0.9), 1.0, "Again!", "e.wav")])
            self.assertEqual(loads, ["cuda"])                            # loaded once


class ChunkDirTests(unittest.TestCase):
    def test_sentence_audio_goes_to_chunk_dir_and_chapter_to_work_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            work, chunks = Path(tmp) / "work", Path(tmp) / "chunks"
            work.mkdir()
            spoken, encoded = [], []

            def speak_all(jobs):
                for _, _, _, wav in jobs:
                    wav.write_bytes(b"x")
                    spoken.append(wav)
            real = cli.audio.encode_chapter
            cli.audio.encode_chapter = lambda pieces, out, bitrate: (encoded.append(pieces), out.write_bytes(b"m4a"))
            try:
                args = SimpleNamespace(bitrate="64k", chunk_dir=chunks)
                out = cli.speak_chapter(speak_all, "kokoro:test", args, 3, [("bm_george", 1.0, "Hi."), 300], work)
            finally:
                cli.audio.encode_chapter = real
            self.assertEqual(out.parent, work)
            self.assertTrue(out.name.startswith("ch00003-"))
            self.assertEqual({wav.parent for wav in spoken}, {chunks})
            self.assertEqual(encoded[0][1], 300)
            self.assertFalse(any(chunks.iterdir()))                  # pieces removed once joined


if __name__ == "__main__":
    unittest.main()
