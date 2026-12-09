"""Offline tests for script.py (no LLM needed): python3 -m unittest discover tests"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import script      # noqa: E402
import textprep    # noqa: E402

PARAGRAPHS = [
    "“Faster!” a soldier barked.",
    "Ji Ning stared at the sky. “So this is the Netherworld?” he murmured.",
    textprep.SCENE_BREAK,
    "The night was quiet.",
]


class FakeClient:
    """Stands in for the OpenAI client; returns the replies given, in turn."""
    def __init__(self, *replies):
        self.replies = list(replies)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **_):
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))])


GOOD = json.dumps([
    {"p": 0, "speaker": "Unknown male", "gender": "male", "text": "Faster!", "delivery": "angry shout",
     "pause_after_ms": 200},
    {"p": 0, "speaker": "NARRATOR", "text": "a soldier barked.", "pause_after_ms": 9999},
    {"p": 1, "speaker": "NARRATOR", "text": "Ji Ning stared at the sky."},
    {"p": 1, "speaker": "JI NING", "gender": "male", "text": "So this is the Netherworld?", "delivery": "dazed"},
    {"p": 1, "speaker": "narrator", "text": "he murmured."},
])
REWRITTEN = json.dumps([{"p": 3, "speaker": "NARRATOR", "text": "It was a silent, peaceful night."}])


class ScriptTests(unittest.TestCase):
    def test_pieces_split_at_scene_breaks(self):
        self.assertEqual(script.pieces(PARAGRAPHS), [[0, 1], [3]])

    def test_good_lines_kept_and_rewrites_fall_back(self):
        client = FakeClient("```json\n" + GOOD + "\n```", REWRITTEN)
        lines, fallbacks = script.script_chapter(client, ["m"], PARAGRAPHS, set())
        self.assertEqual(fallbacks, 1)                          # paragraph 3 was rewritten by the model
        self.assertEqual(lines[-1]["text"], "The night was quiet.")
        self.assertTrue(lines[-2]["scene_break"])
        self.assertEqual(lines[1]["pause_after_ms"], script.PAUSE_RANGE[1])   # clamped
        self.assertEqual(lines[4]["speaker"], script.NARRATOR)                # 'narrator' normalised

    def test_failing_model_falls_back_to_next(self):
        client = FakeClient(RuntimeError("rate limited"), GOOD, REWRITTEN, REWRITTEN)
        lines, fallbacks = script.script_chapter(client, ["a", "b"], PARAGRAPHS, set())
        self.assertIn("JI NING", {line.get("speaker") for line in lines})

    def test_casting_is_case_insensitive_and_skips_narrator_voice(self):
        cast = {}
        lines = [{"speaker": "JI NING", "gender": "male"}, {"speaker": "Ji Ning"},
                 {"speaker": "Yu Wei", "gender": "female"}, {"speaker": "Unknown male", "gender": "male"}]
        added = script.cast_speakers(cast, lines, "bm_lewis")
        self.assertEqual(added, ["JI NING", "Yu Wei", "Unknown male"])
        voices = [voice for _, voice in cast.values()]
        self.assertEqual(voices.count("bm_lewis"), 1)           # only the narrator has it
        self.assertEqual(len(set(voices)), len(voices))

    def test_cast_file_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.cast.txt"
            cast = {}
            script.cast_speakers(cast, [{"speaker": "Ji Ning", "gender": "male"}], "bm_george")
            script.write_cast(path, cast)
            self.assertEqual(script.load_cast(path), cast)

    def test_plan_uses_voices_pauses_and_speech_rules(self):
        lines, _ = script.script_chapter(FakeClient(GOOD, REWRITTEN), ["m"], PARAGRAPHS, set())
        cast = {}
        script.cast_speakers(cast, lines, "bm_george")
        plan = script.plan_script(lines, cast, ["Chapter one"], textprep.Fixes(say_as={"Ji": "Jee"}))
        self.assertEqual(plan[0], ("bm_george", 1.0, "Chapter one"))
        self.assertEqual(plan[2][1], 1.05)                       # 'angry shout' is a little faster
        spoken = [item[2] for item in plan if not isinstance(item, int)]
        self.assertIn("Jee Ning stared at the sky.", spoken)    # fixes file respellings still apply
        self.assertIn(textprep.SCENE_PAUSE_MS, plan)
        self.assertNotIsInstance(plan[-1], int)


if __name__ == "__main__":
    unittest.main()
